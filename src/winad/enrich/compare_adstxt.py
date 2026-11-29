"""The three ads.txt comparisons, each beside what a session observed.

1. Sellers called but not authorised: SSPs the session sent bid requests to whose ads.txt
   domains are not in the file.
2. Authorised DIRECT sellers never seen: DIRECT ad systems that resolve to a WinAd vendor the
   session never called.
3. Likely SSPs: unclassified hosts in ad context whose domain matches an ads.txt domain.

Plus the classifier work list: DIRECT domains no WinAd rule resolves.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from winad.core.classifier import Classifier
from winad.enrich.adstxt import AdsTxt, Problem
from winad.enrich.session import SessionView

AUTHORISED = "authorised"
NOT_LISTED = "not listed"  # none of the vendor's known ads.txt seller domains is in the file
# Only the vendor's traffic hosts could be tried (no ads_txt in rules.yaml): weaker evidence.
NOT_LISTED_BY_HOST = "not listed under its traffic domain (seller domain unknown)"
NO_DOMAIN = "no ads.txt domain known"
_SECOND_LEVEL = ("co", "com", "net", "org", "gov", "ac")


@dataclass(frozen=True)
class CalledSeller:
    vendor: str
    requests: int
    status: str
    relationships: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()


@dataclass(frozen=True)
class AdSystem:
    domain: str
    vendor: str | None
    first_party: bool
    direct: int
    reseller: int
    seen: str  # SEEN_BID, SEEN_CALLED, SEEN_SYNC or "" (no traffic at all)

    @property
    def active(self) -> bool:
        """The session bought from or called this seller (syncs alone don't count)."""
        return self.seen in (SEEN_BID, SEEN_CALLED)


SEEN_BID = "bid requests"
SEEN_CALLED = "called"  # an ad server, library or Prebid Server, which takes no bid request
SEEN_SYNC = "sync only"
_CALLED_CATEGORIES = ("ad_server", "ad_library", "prebid_server", "video")


def _seen(vendor: str | None, view: SessionView) -> str:
    if not vendor or vendor not in view.vendors:
        return ""
    if vendor in view.bidders:
        return SEEN_BID
    if any(view.vendors[vendor].get(cat) for cat in _CALLED_CATEGORIES):
        return SEEN_CALLED
    return SEEN_SYNC


@dataclass(frozen=True)
class LikelySsp:
    host: str
    requests: int
    ads_txt_domain: str
    how: str  # "subdomain" or "same name"
    vendor: str | None = None  # WinAd vendor behind that ads.txt domain, if any


@dataclass
class AdsTxtComparison:
    publisher: str
    session_id: int
    systems: list[AdSystem] = field(default_factory=list)
    called: list[CalledSeller] = field(default_factory=list)
    likely_ssps: list[LikelySsp] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    has_ad_context: bool = True  # False: the session has no ad-context marks to search

    @property
    def not_authorised(self) -> list[CalledSeller]:
        """Called sellers missing from ads.txt, confident ones (NOT_LISTED) first."""
        bad = [c for c in self.called if c.status in (NOT_LISTED, NOT_LISTED_BY_HOST)]
        return sorted(bad, key=lambda c: c.status != NOT_LISTED)

    @property
    def direct_unseen(self) -> list[AdSystem]:
        """DIRECT sellers WinAd knows that the session never bid to or called (sync-only
        traffic included, labelled as such)."""
        return [s for s in self.systems if s.direct and s.vendor and not s.active]

    @property
    def work_list(self) -> list[AdSystem]:
        """DIRECT ad systems no WinAd rule resolves: candidates for new vendor rules."""
        return [s for s in self.systems if s.direct and not s.vendor and not s.first_party]

    def coverage(self) -> tuple[int, int]:
        """(resolved, total) third-party ad system domains."""
        third = [s for s in self.systems if not s.first_party]
        return sum(1 for s in third if s.vendor), len(third)


def _brand(host: str) -> str:
    """The registrable name without its suffix: ads.example.co.uk -> example."""
    labels = host.lower().split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else host


def compare(
    publisher: str, ads: AdsTxt, view: SessionView, classifier: Classifier
) -> AdsTxtComparison:
    out = AdsTxtComparison(
        publisher=publisher,
        session_id=view.id,
        problems=list(ads.problems),
        has_ad_context=view.has_ad_context,
    )
    owners = {publisher.lower(), *(d.lower() for d in ads.variable("ownerdomain"))}

    for domain in ads.domains():
        rels = [r.relationship for r in ads.records if r.domain == domain]
        vendor = classifier.vendor_for_ads_txt(domain)
        out.systems.append(
            AdSystem(
                domain=domain,
                vendor=vendor,
                first_party=domain in owners or classifier.is_ignored(domain),
                direct=rels.count("DIRECT"),
                reseller=rels.count("RESELLER"),
                seen=_seen(vendor, view),
            )
        )

    listed = {r.domain for r in ads.records}
    for vendor, n in sorted(view.bidders.items(), key=lambda kv: (-kv[1], kv[0])):
        domains = classifier.ads_txt_domains(vendor)
        matched = [d for d in domains if d in listed]
        if not domains:
            out.called.append(CalledSeller(vendor, n, NO_DOMAIN))
            continue
        rels = tuple(sorted({r.relationship for r in ads.records if r.domain in matched}))
        if matched:
            status = AUTHORISED
        elif classifier.explicit_ads_txt(vendor):
            status = NOT_LISTED
        else:
            status = NOT_LISTED_BY_HOST
        out.called.append(CalledSeller(vendor, n, status, rels, tuple(matched or domains)))

    all_domains = ads.domains()
    for host, n in sorted(view.unclassified_ad_hosts.items(), key=lambda kv: (-kv[1], kv[0])):
        for d in all_domains:
            if host == d or host.endswith("." + d):
                out.likely_ssps.append(
                    LikelySsp(host, n, d, "subdomain", classifier.vendor_for_ads_txt(d))
                )
                break
        else:
            brand = _brand(host)
            for d in all_domains:
                if len(brand) >= 4 and _brand(d) == brand:
                    out.likely_ssps.append(
                        LikelySsp(host, n, d, "same name", classifier.vendor_for_ads_txt(d))
                    )
                    break
    return out
