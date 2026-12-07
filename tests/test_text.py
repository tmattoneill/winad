from dataclasses import dataclass, field

from winad.core.text import scrub, utf8_bytes, utf8_safe


def test_lone_surrogates_are_replaced_and_split_pairs_rejoined() -> None:
    assert utf8_safe("ok") == "ok"
    assert utf8_safe("a\ud83d b") == "a� b"
    assert utf8_safe("😀") == "\U0001f600"
    assert utf8_bytes("x\udc00") == "x�".encode()


def test_scrub_walks_records() -> None:
    @dataclass
    class Rec:
        text: str
        n: int = 1
        headers: dict = field(default_factory=dict)
        items: list = field(default_factory=list)

    out = scrub(Rec("a\ud83d", headers={"k\ud83d": ("v\ud83d",)}, items=["\ud83d"]))
    assert out == Rec("a�", headers={"k�": ("v�",)}, items=["�"])
