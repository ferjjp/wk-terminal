"""Headless drive of the parts modal: item screen, review session (gated before answering), lessons."""
import asyncio, os, sys, tempfile
from pathlib import Path

os.environ.setdefault("WK_IMAGES", "unicode")
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="wk-drive-")
sys.path.insert(0, str(Path(__file__).parent))
import resvg_py
from fixtures import FakeAPI, build_db
from wanikani_tui.app import WKApp
from wanikani_tui.core import Core
from wanikani_tui.screens import PartsScreen, SessionScreen, SubjectScreen
from wanikani_tui.session import Part

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "."); OUT.mkdir(parents=True, exist_ok=True)

def shot(app, name):
    (OUT / f"{name}.png").write_bytes(resvg_py.svg_to_bytes(svg_string=app.export_screenshot(), width=1400))

async def main():
    core = Core(FakeAPI(), build_db(":memory:"))
    app = WKApp(core, skip_sync=True)
    async with app.run_test(size=(120, 44)) as pilot:
        await pilot.pause()
        # item screen: vocabulary 新聞 -> kanji
        app.push_screen(SubjectScreen(core.subject(21))); await pilot.pause(0.5)
        await pilot.press("c"); await pilot.pause(0.3)
        assert isinstance(app.screen, PartsScreen), type(app.screen)
        shot(app, "parts-vocab")
        await pilot.press("1"); await pilot.pause(0.5)
        assert isinstance(app.screen, SubjectScreen) and app.screen.subject.id == 10, app.screen
        # kanji 水 -> radicals, c toggles closed
        await pilot.press("c"); await pilot.pause(0.3)
        assert isinstance(app.screen, PartsScreen) and len(app.screen.parts) == 2
        shot(app, "parts-kanji")
        await pilot.press("c"); await pilot.pause(0.3)
        assert isinstance(app.screen, SubjectScreen)
        # radical: nothing to show
        app.push_screen(SubjectScreen(core.subject(1))); await pilot.pause(0.5)
        await pilot.press("c"); await pilot.pause(0.3)
        assert isinstance(app.screen, SubjectScreen)
        for _ in range(3):
            await pilot.press("escape"); await pilot.pause(0.2)
        # review: typing c goes into the box; after the verdict it opens the parts
        await pilot.press("r"); await pilot.pause(0.5)
        scr = app.screen; assert isinstance(scr, SessionScreen), type(scr)
        seen = False
        for _ in range(40):
            if not isinstance(app.screen, SessionScreen):
                break
            item, part = scr.current
            s = item.subject
            if part is Part.MEANING and s.component_ids:
                await pilot.press("c"); await pilot.pause()
                assert isinstance(app.screen, SessionScreen) and scr.query_one("#answer").value == "c", scr.query_one("#answer").value
                await pilot.press("backspace")
            ans = s.accepted_meanings[0] if part is Part.MEANING else {"すい": "sui", "いち": "ichi", "みず": "mizu", "しんぶん": "shinnbunn", "にん": "ninn"}.get(s.accepted_readings[0], "a")
            await pilot.press(*list(ans), "enter"); await pilot.pause(0.2)
            if part is Part.MEANING and s.component_ids and not seen and scr.awaiting:
                fb = str(scr.query_one("#feedback").render())
                assert "c parts" in fb, fb
                shot(app, "review-feedback")
                await pilot.press("c"); await pilot.pause(0.3)
                assert isinstance(app.screen, PartsScreen), type(app.screen)
                shot(app, "review-parts")
                await pilot.press("escape"); await pilot.pause(0.3)
                assert isinstance(app.screen, SessionScreen)
                seen = True
                print("feedback:", fb.splitlines()[:3])
            if isinstance(app.screen, SessionScreen) and scr.awaiting:
                await pilot.press("enter"); await pilot.pause(0.2)
        assert seen
        print("parts modal ok")

asyncio.run(main())
