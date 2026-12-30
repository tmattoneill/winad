// WinAd ad hooks: read-only listeners for Prebid.js and Google Publisher Tag.
//
// Injected by WinAd into the app's pages before their scripts run
// (Page.addScriptToEvaluateOnNewDocument). Events go back to WinAd through the __winad
// binding (Runtime.addBinding) as compact JSON.
//
// Rules (WinAd principle 1, "observe, never modify"):
//   - Never call anything that changes ad behaviour: no requestBids, refresh, setTargeting,
//     setConfig, display, destroySlots, ...
//   - Never create or replace page globals: wait for the libraries the page loads itself.
//   - Only read: onEvent / addEventListener registrations, getEvents, getConfig, getters.
//   - Never throw into the page: every callback is wrapped.
(function () {
  "use strict";

  var binding = typeof window.__winad === "function" ? window.__winad : null;
  if (!binding) return;

  var started = Date.now();
  var hookedPrebid = {}; // global name -> true
  var hookedGpt = false;

  function send(event) {
    try {
      event.t = Date.now();
      binding(JSON.stringify(event));
    } catch (e) {
      // A payload that can't be serialised is dropped rather than breaking the page.
    }
  }

  function safe(fn) {
    return function () {
      try {
        return fn.apply(this, arguments);
      } catch (e) {
        send({ lib: "winad", type: "hookError", message: String((e && e.message) || e) });
      }
    };
  }

  function num(v) {
    return typeof v === "number" && isFinite(v) ? v : null;
  }

  function str(v, max) {
    if (v === undefined || v === null) return null;
    var s = String(v);
    return s.length > (max || 500) ? s.slice(0, max || 500) : s;
  }

  function sizeOf(w, h) {
    return num(w) !== null && num(h) !== null ? w + "x" + h : null;
  }

  function keys(obj) {
    return obj && typeof obj === "object" ? Object.keys(obj) : [];
  }

  // -- Prebid.js ---------------------------------------------------------------------

  var PREBID_EVENTS = [
    "auctionInit", "bidRequested", "bidResponse", "noBid", "bidTimeout", "bidRejected",
    "auctionEnd", "bidWon", "adRenderSucceeded", "adRenderFailed",
  ];

  function adUnitSummary(u) {
    var mt = u && u.mediaTypes;
    var video = mt && mt.video;
    return {
      code: str(u && u.code),
      mediaTypes: keys(mt),
      sizes: (mt && mt.banner && mt.banner.sizes) || (u && u.sizes) || null,
      video: video
        ? {
            context: str(video.context),
            playerSize: video.playerSize || null,
            placement: num(video.placement),
            plcmt: num(video.plcmt),
            mimes: video.mimes || null,
            protocols: video.protocols || null,
          }
        : null,
      bidders: ((u && u.bids) || []).map(function (b) { return str(b && b.bidder); }),
    };
  }

  function floorSummary(f) {
    if (!f || typeof f !== "object") return null;
    return {
      value: num(f.floorValue),
      rule: str(f.floorRule),
      ruleValue: num(f.floorRuleValue),
      currency: str(f.floorCurrency),
      cpmAfterAdjustments: num(f.cpmAfterAdjustments),
    };
  }

  function bidSummary(b) {
    var meta = (b && b.meta) || {};
    return {
      auctionId: str(b.auctionId),
      bidder: str(b.bidderCode || b.bidder),
      adUnitCode: str(b.adUnitCode),
      cpm: num(b.cpm),
      currency: str(b.currency),
      // The bidder's own price before conversion and bidCpmAdjustment. Older Prebid versions
      // set these; current Prebid overwrites cpm in place, so they are often absent.
      originalCpm: num(b.originalCpm),
      originalCurrency: str(b.originalCurrency),
      size: str(b.size) || sizeOf(b.width, b.height),
      mediaType: str(b.mediaType),
      source: str(b.source),
      timeToRespond: num(b.timeToRespond),
      dealId: str(b.dealId),
      adId: str(b.adId),
      requestId: str(b.requestId),
      creativeId: str(b.creativeId),
      netRevenue: typeof b.netRevenue === "boolean" ? b.netRevenue : null,
      ttl: num(b.ttl),
      hasVastXml: !!b.vastXml,
      vastUrl: str(b.vastUrl, 2000),
      videoCacheKey: str(b.videoCacheKey),
      status: str(b.status),
      rejectionReason: str(b.rejectionReason),
      // The price floors module's verdict on this bid (absent when the module is off).
      floor: floorSummary(b.floorData),
      meta: {
        advertiserDomains: meta.advertiserDomains || null,
        networkName: str(meta.networkName),
        dspName: str(meta.dspName),
        brandName: str(meta.brandName),
        demandSource: str(meta.demandSource),
        mediaType: str(meta.mediaType),
      },
    };
  }

  function mapPrebid(type, args) {
    var a = args || {};
    switch (type) {
      case "auctionInit":
        return {
          auctionId: str(a.auctionId),
          timeout: num(a.timeout),
          adUnits: (a.adUnits || []).map(adUnitSummary),
        };
      case "bidRequested":
        return {
          auctionId: str(a.auctionId),
          bidder: str(a.bidderCode),
          source: str(a.src),
          timeout: num(a.timeout),
          bids: (a.bids || []).map(function (b) {
            return {
              adUnitCode: str(b.adUnitCode),
              bidId: str(b.bidId),
              mediaTypes: keys(b.mediaTypes),
              sizes: b.sizes || null,
            };
          }),
        };
      case "bidResponse":
      case "bidWon":
      case "bidRejected":
        return bidSummary(a);
      case "noBid":
        return {
          auctionId: str(a.auctionId),
          bidder: str(a.bidder || a.bidderCode),
          adUnitCode: str(a.adUnitCode),
          bidId: str(a.bidId),
          source: str(a.src || a.source),
        };
      case "auctionEnd":
        return {
          auctionId: str(a.auctionId),
          timeout: num(a.timeout),
          start: num(a.timestamp),
          end: num(a.auctionEnd),
          adUnitCodes: a.adUnitCodes || null,
          bidsReceived: (a.bidsReceived || []).length,
          noBids: (a.noBids || []).length,
        };
      case "adRenderSucceeded":
        return { adId: str(a.adId), bid: a.bid ? bidSummary(a.bid) : null };
      case "adRenderFailed":
        return {
          adId: str(a.adId),
          reason: str(a.reason),
          message: str(a.message),
          bid: a.bid ? bidSummary(a.bid) : null,
        };
      default:
        return {};
    }
  }

  function prebidConfig(p) {
    var c = {};
    try {
      var cfg = typeof p.getConfig === "function" ? p.getConfig() : {};
      var s2s = cfg.s2sConfig;
      var s2sList = Array.isArray(s2s) ? s2s : s2s ? [s2s] : [];
      c = {
        bidderTimeout: num(cfg.bidderTimeout),
        priceGranularity: typeof cfg.priceGranularity === "string" ? cfg.priceGranularity : null,
        enableSendAllBids: typeof cfg.enableSendAllBids === "boolean" ? cfg.enableSendAllBids : null,
        s2s: s2sList.map(function (s) {
          return {
            bidders: s.bidders || null,
            endpoint: str((s.endpoint && (s.endpoint.p1Consent || s.endpoint)) || null, 300),
            timeout: num(s.timeout),
            enabled: s.enabled !== false,
          };
        }),
        userIds: ((cfg.userSync && cfg.userSync.userIds) || []).map(function (u) {
          return str(u && u.name);
        }),
        consentManagement: keys(cfg.consentManagement),
      };
    } catch (e) {
      c = { error: String((e && e.message) || e) };
    }
    return c;
  }

  function hookPrebid(name) {
    var p = window[name];
    if (!p || typeof p.onEvent !== "function" || hookedPrebid[name]) return;
    hookedPrebid[name] = true;
    var version = str(p.version);
    var base = { lib: "prebid", instance: name, version: version };

    function emit(type, args, backfill) {
      if (type === "bidTimeout" && Array.isArray(args)) {
        // One event per timed-out bid request.
        args.forEach(function (b) {
          send(Object.assign({ type: "bidTimeout", backfill: !!backfill }, base, {
            data: {
              auctionId: str(b && b.auctionId),
              bidder: str(b && (b.bidder || b.bidderCode)),
              adUnitCode: str(b && b.adUnitCode),
              bidId: str(b && b.bidId),
            },
          }));
        });
        return;
      }
      var data = mapPrebid(type, args);
      if (type === "auctionEnd" && typeof p.getAdserverTargeting === "function") {
        data.targeting = p.getAdserverTargeting();
      }
      send(Object.assign({ type: type, backfill: !!backfill }, base, { data: data }));
    }

    send(Object.assign({ type: "instance" }, base, { data: prebidConfig(p) }));
    // Events that happened before WinAd saw this instance, then live ones. Both calls are
    // synchronous, so nothing can fire in between.
    if (typeof p.getEvents === "function") {
      (p.getEvents() || []).forEach(safe(function (e) {
        if (PREBID_EVENTS.indexOf(e.eventType) >= 0) emit(e.eventType, e.args, true);
      }));
    }
    PREBID_EVENTS.forEach(function (type) {
      p.onEvent(type, safe(function (args) { emit(type, args, false); }));
    });
  }

  function findPrebid() {
    var names = Array.isArray(window._pbjsGlobals) ? window._pbjsGlobals : [];
    if (names.indexOf("pbjs") < 0 && window.pbjs) names = names.concat(["pbjs"]);
    names.forEach(safe(hookPrebid));
  }

  // -- Google Publisher Tag ----------------------------------------------------------

  var GPT_EVENTS = [
    "slotRequested", "slotResponseReceived", "slotRenderEnded", "slotOnload",
    "impressionViewable", "slotVisibilityChanged",
  ];
  var MAX_TARGETING_KEYS = 80;
  var MAX_TARGETING_VALUES = 20;

  // Key-values read from a slot or from pubads (page level): getTargetingKeys and
  // getTargeting only read. Capped, so a page with thousands of values can't flood a capture.
  function targetingOf(source) {
    var out = {};
    if (!source || typeof source.getTargetingKeys !== "function") return out;
    try {
      (source.getTargetingKeys() || []).slice(0, MAX_TARGETING_KEYS).forEach(function (k) {
        var values = source.getTargeting(k);
        values = Array.isArray(values) ? values : [values];
        out[str(k, 100)] = values.slice(0, MAX_TARGETING_VALUES).map(function (v) {
          return str(v, 200);
        });
      });
    } catch (e) {}
    return out;
  }

  function idList(v) {
    return Array.isArray(v) ? v.slice(0, 50).filter(function (x) { return num(x) !== null; }) : null;
  }

  function slotInfo(slot) {
    var info = { adUnitPath: null, elementId: null, hb: {}, targeting: {} };
    if (!slot) return info;
    info.adUnitPath = str(slot.getAdUnitPath && slot.getAdUnitPath());
    info.elementId = str(slot.getSlotElementId && slot.getSlotElementId());
    info.targeting = targetingOf(slot);
    Object.keys(info.targeting).forEach(function (k) {
      if (k.indexOf("hb_") === 0) info.hb[k] = info.targeting[k];
    });
    try {
      var exclusions = slot.getCategoryExclusions ? slot.getCategoryExclusions() : null;
      if (Array.isArray(exclusions) && exclusions.length) {
        info.categoryExclusions = exclusions.slice(0, 20).map(function (x) { return str(x, 100); });
      }
    } catch (e) {}
    return info;
  }

  function hookGpt() {
    var g = window.googletag;
    if (hookedGpt || !g || !g.apiReady || typeof g.pubads !== "function") return;
    hookedGpt = true;
    var version = null;
    try { version = str(g.getVersion && g.getVersion()); } catch (e) {}
    var pubads = g.pubads();
    GPT_EVENTS.forEach(function (type) {
      var listener = safe(function (ev) {
        var data = slotInfo(ev.slot);
        if (type === "slotRequested") {
          // Page-level key-values as they stood when the slot was requested.
          data.pageTargeting = targetingOf(pubads);
        } else if (type === "slotRenderEnded") {
          data.isEmpty = !!ev.isEmpty;
          data.size = Array.isArray(ev.size) ? ev.size.join("x") : str(ev.size);
          data.lineItemId = ev.lineItemId || null;
          data.creativeId = ev.creativeId || null;
          data.advertiserId = ev.advertiserId || null;
          data.campaignId = ev.campaignId || null;  // the order
          data.isBackfill = !!ev.isBackfill;
          data.sourceAgnosticLineItemId = ev.sourceAgnosticLineItemId || null;
          data.sourceAgnosticCreativeId = ev.sourceAgnosticCreativeId || null;
          data.creativeTemplateId = ev.creativeTemplateId || null;
          data.labelIds = idList(ev.labelIds);
          data.yieldGroupIds = idList(ev.yieldGroupIds);
          data.companyIds = idList(ev.companyIds);
          data.slotContentChanged = typeof ev.slotContentChanged === "boolean" ? ev.slotContentChanged : null;
          data.responseIdentifier = str(ev.responseIdentifier, 200);
        } else if (type === "slotVisibilityChanged") {
          data.inViewPercentage = num(ev.inViewPercentage);
        }
        send({ lib: "gpt", type: type, version: version, data: data });
      });
      // One event type GPT doesn't know must not stop the rest from being heard.
      try { pubads.addEventListener(type, listener); } catch (e) {}
    });
    send({ lib: "gpt", type: "instance", version: version, data: {} });
  }

  // -- discovery ---------------------------------------------------------------------

  // Fast at first (libraries load in the first seconds), then slower, then occasionally
  // for instances that load late. Checking is a few property reads.
  function tick() {
    findPrebid();
    hookGpt();
    var age = Date.now() - started;
    setTimeout(safe(tick), age < 20000 ? 250 : age < 120000 ? 1000 : 5000);
  }
  safe(tick)();
})();
