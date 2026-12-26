import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from wanikani_tui import voice


def test_to_hiragana_and_long_vowels():
    assert voice.to_hiragana("トーキョー。") == "とおきょお"
    assert voice.to_hiragana(" じょし！") == "じょし"
    assert voice.to_hiragana("ひっ") == "ひ"            # clipped ending
    assert voice.to_hiragana("がっこう") == "がっこう"    # a real sokuon stays
    assert voice.phonetic_key("とうきょう") == voice.phonetic_key("トーキョー")
    assert voice.phonetic_key("せんせい") == voice.phonetic_key("センセー")
    assert voice.phonetic_key("おう") != voice.phonetic_key("お")


def test_reading_answer_uses_the_items_spelling_when_it_sounds_the_same():
    assert voice.reading_answer("トーキョー", ["とうきょう"]) == "とうきょう"
    assert voice.reading_answer("みず", ["すい", "みず"]) == "みず"
    assert voice.reading_answer("かわ。", ["すい", "みず"]) == "かわ"      # heard something else: kept as heard
    assert voice.reading_answer("てーぶる", ["テーブル"]) == "テーブル"


def test_meaning_variants():
    assert voice.meaning_variants("Water.") == ["water"]
    assert "four" in voice.meaning_variants("for")
    assert voice.meaning_variants("1")[:2] == ["1", "one"]
    assert "ten thousand" in voice.meaning_variants("10,000")
    assert voice.meaning_variants("The mountain")[-1] == "mountain"
    assert voice.meaning_variants("  ") == []


def test_kana_blocking_tokens():
    assert voice._blocks_kana("水".encode())
    assert voice._blocks_kana(b"\xe6")                 # the first byte of a kanji on its own
    assert voice._blocks_kana(b" 20") and voice._blocks_kana("２".encode())
    assert not voice._blocks_kana("みず".encode()) and not voice._blocks_kana("カ".encode()) and not voice._blocks_kana(b"\xe3")
    dec = voice._gpt2_byte_decoder()
    assert dec["Ġ"] == 0x20 and dec["a"] == ord("a") and len(dec) == 256


def test_recorder_stops_on_silence_after_speech(monkeypatch):
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(0)
    quiet = (rng.normal(0, 40, voice.CHUNK * 20)).astype(np.int16).tobytes()                  # 0.6 s of room noise
    speech = (np.sin(np.arange(voice.CHUNK * 25) / 6.0) * 9000).astype(np.int16).tobytes()   # 0.75 s of "speech"
    tail = (rng.normal(0, 40, voice.CHUNK * 200)).astype(np.int16).tobytes()                 # 6 s of silence

    class FakeProc:
        def __init__(self):
            import io
            self.stdout, self.stderr = io.BytesIO(quiet + speech + tail), io.BytesIO(b"")
        def terminate(self): pass
        def wait(self, timeout=None): return 0
        def kill(self): pass

    monkeypatch.setattr(voice, "recorder_command", lambda device="": ["fake"])
    monkeypatch.setattr(voice.subprocess, "Popen", lambda *a, **k: FakeProc())
    rec = voice.Recorder(silence_ms=600)
    audio = rec.record()
    assert audio is not None and rec.speaking
    secs = len(audio) / voice.RATE
    assert 0.9 < secs < 1.9, secs          # pre-roll + speech + the silence that ended it, not the whole 7 s

    monkeypatch.setattr(voice.subprocess, "Popen", lambda *a, **k: type("P", (FakeProc,), {"__init__": lambda self: (setattr(self, "stdout", __import__("io").BytesIO(tail)), setattr(self, "stderr", __import__("io").BytesIO(b"")))[0]})())
    rec = voice.Recorder(silence_ms=600, wait_seconds=1.0)
    assert rec.record() is None             # only silence: gives up


def test_speech_at_the_very_start_is_still_found():
    # talking from the first chunk used to inflate the noise estimate so nothing was ever "loud"
    rms = [5000.0] * 25 + [60.0] * 30
    first, trailing = voice._speech_span(rms)
    assert first == 0 and trailing == 30
    assert voice._speech_span([60.0, 70.0, 65.0] * 20) == (-1, 0)
    assert voice._speech_span([5000.0] * 25)[0] == -1      # no silence yet: cannot tell, keep listening


def test_available_reports_missing_extra(monkeypatch):
    monkeypatch.setattr(voice.importlib.util, "find_spec", lambda name: None)
    ok, why = voice.available()
    assert not ok and "wk-terminal[voice]" in why
