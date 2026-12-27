"""Headless drive: spoken answers (F4) with a fake recorder and transcriber."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("WK_IMAGES", "none")
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="wk-drive-")
sys.path.insert(0, str(Path(__file__).parent))

from fixtures import FakeAPI, build_db
from textual.widgets import Input, Static
from wanikani_tui import voice
from wanikani_tui.app import WKApp
from wanikani_tui.config import settings
from wanikani_tui.core import Core
from wanikani_tui.models import Assignment
from wanikani_tui.screens import SessionScreen
from wanikani_tui.session import Item, Part

SAY = {"text": "", "audio": object(), "delay": 0.2}


class FakeRecorder:
    def __init__(self, *a, **k):
        self.level, self.speaking, self.error, self._stop, self.ready = 0.3, True, "", False, True
    def stop(self): self._stop = True
    def cancel(self): self._stop = True; SAY["cancelled"] = True
    def record(self):
        import time
        t = time.time()
        while time.time() - t < SAY["delay"] and not self._stop:
            time.sleep(0.02)
        return None if SAY.get("cancelled") else SAY["audio"]


class FakeTranscriber:
    device = "fake"
    def load(self): pass
    def transcribe(self, audio, lang, kana_only=False):
        SAY["lang"] = (lang, kana_only)
        return SAY["text"]
    def alternatives(self, audio, n=5):
        return SAY.get("alts", [])[:n]


voice.available = lambda device="": (True, "")
voice.Recorder = FakeRecorder
voice.get_transcriber = lambda model, device: FakeTranscriber()


async def speak(pilot, scr, text, delay=0.2):
    SAY.update(text=text, delay=delay); SAY.pop("cancelled", None)
    await pilot.press("f4")
    for _ in range(60):
        await pilot.pause(0.05)
        if scr.voice_state == "idle":
            break


async def main() -> None:
    db = build_db(":memory:"); core = Core(FakeAPI(), db)
    water = core.subject(10)   # kanji 水: すい accepted, みず is the other reading
    def item(part):
        it = Item.build(water, Assignment(110, {"subject_id": 10, "srs_stage": 3})); it.need = {part}; return it
    settings().voice_auto_submit = "correct"
    app = WKApp(core, skip_sync=True)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        # reading, heard correctly in katakana with punctuation -> auto-submitted as correct
        it = item(Part.READING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        await speak(pilot, scr, "スイ。")
        assert SAY["lang"] == ("ja", True)
        assert scr.awaiting and it.wrong[Part.READING] == 0 and scr.query_one("#answer", Input).value == "すい", (scr.awaiting, scr.query_one("#answer", Input).value)
        print("reading heard right -> submitted:", scr.query_one("#feedback", Static).visual.plain.splitlines()[0])
        scr.dismiss([]); await pilot.pause()
        # the other reading -> the usual retry hint, no penalty
        it = item(Part.READING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        await speak(pilot, scr, "みず")
        assert not scr.awaiting and it.wrong[Part.READING] == 0
        print("other reading -> retry hint:", scr.query_one("#feedback", Static).visual.plain[:60])
        # a mishearing -> stays in the box, not counted
        await speak(pilot, scr, "かわ")
        assert not scr.awaiting and it.wrong[Part.READING] == 0 and scr.query_one("#answer", Input).value == "かわ"
        print("misheard -> waits:", scr.query_one("#feedback", Static).visual.plain[:70])
        await pilot.press("enter"); await pilot.pause()   # the user confirms it anyway
        assert scr.awaiting and it.wrong[Part.READING] == 1
        scr.dismiss([]); await pilot.pause()
        # first guess wrong but the right reading is among the runner-up guesses -> accepted
        it = item(Part.READING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        SAY["alts"] = ["つい。", "すい。", "つい"]
        settings().voice_alternatives = 1   # first guess only: it waits
        await speak(pilot, scr, "つい。")
        assert not scr.awaiting and scr.query_one("#answer", Input).value == "つい"
        settings().voice_alternatives = 5
        await speak(pilot, scr, "つい。")
        assert scr.awaiting and it.wrong[Part.READING] == 0 and scr.query_one("#answer", Input).value == "すい", scr.query_one("#answer", Input).value
        print("runner-up guess is right -> submitted; with alternatives = 1 it waits")
        SAY["alts"] = []
        scr.dismiss([]); await pilot.pause()
        # meaning in English, homophone fixed up
        it = item(Part.MEANING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        await speak(pilot, scr, " Water.")
        assert SAY["lang"] == ("en", False) and scr.awaiting and it.wrong[Part.MEANING] == 0
        print("meaning heard right -> submitted")
        scr.dismiss([]); await pilot.pause()
        # Esc while listening cancels the recording instead of leaving the session
        it = item(Part.MEANING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        SAY.update(text="water", delay=3.0); SAY.pop("cancelled", None)
        await pilot.press("f4"); await pilot.pause(0.3)
        assert scr.voice_state == "listening", scr.voice_state
        meter = scr.query_one("#feedback", Static).visual.plain
        await pilot.press("escape"); await pilot.pause(0.3)
        assert scr.voice_state == "idle" and app.screen is scr and not scr.awaiting
        print("listening shows:", meter.splitlines()[0][:40], "| esc cancels, session stays open")
        # auto_submit = never
        settings().voice_auto_submit = "never"
        await speak(pilot, scr, "water")
        assert not scr.awaiting and scr.query_one("#answer", Input).value == "water"
        print("auto_submit never -> waits for Enter")
        settings().voice_auto_submit = "correct"
        scr.dismiss([]); await pilot.pause()
        # voice mode: f5 starts listening without f4, a right answer moves on by itself and it listens again
        settings().voice_auto_continue = 0.4
        a, b = item(Part.MEANING), item(Part.MEANING)
        scr = SessionScreen("study", [a, b]); app.push_screen(scr); await pilot.pause()
        SAY.update(text="water", delay=0.3); SAY.pop("cancelled", None)
        assert not scr.voice_mode and scr.voice_state == "idle"
        await pilot.press("f5"); await pilot.pause(0.15)
        assert scr.voice_mode and scr.voice_state in ("loading", "listening"), scr.voice_state
        assert "voice mode" in scr.query_one("#status", Static).visual.plain
        first = scr.current
        for _ in range(80):
            await pilot.pause(0.05)
            if scr.current != first and scr.voice_state == "listening":
                break
        assert scr.current != first and not scr.awaiting and scr.voice_state == "listening", (scr.current is first, scr.awaiting, scr.voice_state)
        print("voice mode: listened by itself, moved on after a right answer, listening again")
        await pilot.press("f5"); await pilot.pause(0.3)
        assert not scr.voice_mode and scr.voice_state == "idle" and "voice mode" not in scr.query_one("#status", Static).visual.plain
        print("f5 again: off, microphone released")
        # a wrong spoken answer in voice mode stays put and listens again; the second take can be right
        SAY.update(text="fire", delay=0.2); SAY.pop("cancelled", None)
        await pilot.press("f5"); await pilot.pause(0.1)
        cur = scr.current
        for _ in range(60):
            await pilot.pause(0.05)
            if scr.query_one("#answer", Input).value == "fire" and scr.voice_state == "listening":
                break
        SAY.update(text="water", delay=1.0)
        await pilot.pause(0.3)
        shown = scr.query_one("#feedback", Static).visual.plain
        assert scr.current == cur and not scr.awaiting and scr.voice_state == "listening", scr.voice_state
        assert "heard: fire" in shown and ("listening" in shown or "hearing" in shown or "microphone" in shown), shown
        for _ in range(80):
            await pilot.pause(0.05)
            if scr.awaiting:
                break
        assert scr.awaiting and cur[0].wrong[Part.MEANING] == 0 and scr.query_one("#answer", Input).value == "water"
        print("voice mode: a wrong answer listens again, second take right ->", shown.splitlines()[0])
        scr.dismiss([]); await pilot.pause()
        # Enter while it listens again submits what was heard
        it = item(Part.MEANING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        SAY.update(text="fire", delay=0.2); SAY.pop("cancelled", None)
        await pilot.press("f5")
        for _ in range(60):
            await pilot.pause(0.05)
            if scr.query_one("#answer", Input).value == "fire" and scr.voice_state == "listening":
                break
        await pilot.press("enter"); await pilot.pause(0.3)
        assert scr.awaiting and it.wrong[Part.MEANING] == 1 and scr.voice_state == "idle", (scr.awaiting, scr.voice_state)
        print("voice mode: Enter during the second take submits the heard answer")
        scr.dismiss([]); await pilot.pause()
        # another reading (kun'yomi where on'yomi is wanted): the hint stays and it listens again
        it = item(Part.READING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        SAY.pop("cancelled", None)
        from wanikani_tui.answers import check_reading
        other = next((r["reading"] for r in it.subject.readings if r["reading"] not in it.subject.accepted_readings), None)
        if other:
            SAY.update(text=other, delay=0.2)
            await pilot.press("f5")
            for _ in range(60):
                await pilot.pause(0.05)
                if scr.voice_state == "listening" and scr._voice_note is not None:
                    break
            shown = scr.query_one("#feedback", Static).visual.plain
            assert not scr.awaiting and scr.voice_state == "listening" and it.wrong[Part.READING] == 0, scr.voice_state
            print("voice mode: other reading -> hint kept, listening again:", shown.splitlines()[0][:60])
        else:
            print("SKIPPED other-reading case: fixture item has no non-accepted reading")

        scr.dismiss([]); await pilot.pause()
        # nothing heard: it tries a few more times, then stops holding the microphone
        it = item(Part.MEANING); scr = SessionScreen("study", [it]); app.push_screen(scr); await pilot.pause()
        SAY.pop("cancelled", None); SAY.update(audio=None, delay=0.1)
        await pilot.press("f5")
        for _ in range(120):
            await pilot.pause(0.05)
            if scr._voice_silent >= 4 and scr.voice_state == "idle":
                break
        await pilot.pause(1.0)
        shown = scr.query_one("#feedback", Static).visual.plain
        assert scr._voice_silent == 4 and scr.voice_state == "idle" and "waiting" in shown, (scr._voice_silent, scr.voice_state, shown)
        print("voice mode: silence ->", shown)


asyncio.run(main())
