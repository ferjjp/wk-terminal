"""Spoken answers: record from the microphone, stop on silence, transcribe locally with faster-whisper.

Optional: needs the `voice` extra (`uv tool install 'wk-terminal[voice]'`) and a recorder on PATH
(arecord / pw-record on Linux, ffmpeg anywhere). Nothing leaves the machine.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from typing import Any

log = logging.getLogger("wk.voice")

RATE = 16000
CHUNK = 480  # 30 ms of 16 kHz mono
INSTALL_HINT = "uv tool install 'wk-terminal[voice]'   (from a clone: uv tool install --editable '.[voice]' --reinstall)"


# --------------------------------------------------------------------------- availability


def recorder_command(device: str = "") -> list[str] | None:
    """A command that writes raw 16 kHz mono s16le PCM to stdout until it is terminated."""
    if sys.platform.startswith("linux"):
        if shutil.which("arecord"):
            return ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw"] + (["-D", device] if device else [])
        if shutil.which("pw-record"):
            return ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16"] + (["--target", device] if device else []) + ["-"]
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-loglevel", "error", "-f", "pulse", "-i", device or "default", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    elif sys.platform == "darwin" and shutil.which("ffmpeg"):
        return ["ffmpeg", "-loglevel", "error", "-f", "avfoundation", "-i", f":{device or 'default'}", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    return None


def available(device: str = "") -> tuple[bool, str]:
    if importlib.util.find_spec("faster_whisper") is None:
        return False, f"voice answers need the speech extra: {INSTALL_HINT}"
    if recorder_command(device) is None:
        return False, "no recorder found: install alsa-utils or pipewire (Linux), or ffmpeg"
    return True, ""


# --------------------------------------------------------------------------- recording


def _speech_span(rms: list[float]) -> tuple[int, int]:
    """(index of the first chunk of speech or -1, number of quiet chunks at the end) for a take so far."""
    ordered = sorted(rms)
    floor = ordered[len(ordered) // 5]
    threshold = max(floor * 3.0, 300.0)
    first = -1
    run = 0
    for i, v in enumerate(rms):
        run = run + 1 if v > threshold else 0
        if run >= 3:
            first = i - 2
            break
    if first < 0:
        return -1, 0
    trailing = 0
    for v in reversed(rms):
        if v > threshold:
            break
        trailing += 1
    return first, trailing


class Recorder:
    """One utterance: starts on `record()`, ends on silence after speech, on stop(), or on a time limit."""

    def __init__(self, device: str = "", silence_ms: int = 700, max_seconds: float = 10.0, wait_seconds: float = 6.0) -> None:
        self.device = device
        self.silence_chunks = max(5, int(silence_ms / 30))
        self.max_chunks = int(max_seconds * 1000 / 30)
        self.wait_chunks = int(wait_seconds * 1000 / 30)
        self.level = 0.0          # 0..1, for a meter
        self.ready = False        # the recorder has started delivering audio
        self.speaking = False
        self.error = ""
        self._stop = threading.Event()
        self._cancelled = False
        self._proc: subprocess.Popen | None = None

    def stop(self) -> None:
        self._stop.set()

    def cancel(self) -> None:
        self._cancelled = True
        self._stop.set()

    def record(self) -> Any | None:
        """Blocks. Returns float32 samples in [-1, 1] (numpy), or None when cancelled / nothing was said."""
        import numpy as np

        cmd = recorder_command(self.device)
        if cmd is None:
            self.error = "no recorder"
            return None
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            self.error = str(exc)
            return None
        chunks: list[bytes] = []
        rms_seen: list[float] = []
        first_speech = -1
        try:
            while not self._stop.is_set() and len(chunks) < self.max_chunks:
                data = self._proc.stdout.read(CHUNK * 2)
                if len(data) < CHUNK * 2:
                    err = (self._proc.stderr.read() or b"").decode("utf-8", "replace").strip()
                    if err and not chunks:
                        self.error = err.splitlines()[-1][:200]
                    break
                self.ready = True
                chunks.append(data)
                rms = float(np.sqrt(np.mean(np.frombuffer(data, dtype=np.int16).astype(np.float32) ** 2)))
                rms_seen.append(rms)
                self.level = min(1.0, rms / 6000.0)
                if len(rms_seen) < 5:  # ~150 ms to settle before judging anything
                    continue
                # Judge the whole take again on every chunk: someone who starts talking at once raises the
                # noise estimate, and only the silence afterwards reveals that the start was speech.
                first_speech, trailing = _speech_span(rms_seen)
                self.speaking = first_speech >= 0
                if first_speech >= 0:
                    if trailing >= self.silence_chunks:
                        break
                elif len(chunks) >= self.wait_chunks:
                    break
        finally:
            self.level = 0.0
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                try:
                    self._proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self._cancelled or not chunks:
            return None
        if first_speech < 0 and not self._stop.is_set():
            return None  # timed out without hearing anything
        start = max(0, (first_speech if first_speech >= 0 else 0) - 8)  # ~240 ms of pre-roll
        pcm = np.frombuffer(b"".join(chunks[start:]), dtype=np.int16).astype(np.float32) / 32768.0
        return pcm if len(pcm) >= RATE // 5 else None


# --------------------------------------------------------------------------- transcription

def _gpt2_byte_decoder() -> dict[str, int]:
    """Whisper's vocabulary spells tokens with one symbol per byte (the GPT-2 scheme); this maps them back."""
    bs = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {chr(c): b for b, c in zip(bs, cs)}


def _blocks_kana(raw: bytes) -> bool:
    """True for tokens that would put kanji or digits into a reading: bytes 0xE4-0xE9 only ever begin
    U+4000-U+9FFF, and a number has to come out as にまん, not 2万. Latin tokens are left alone on purpose:
    there are ~45k of them and suppressing that many makes every decoding step crawl; stray Latin output is
    treated as "not understood" afterwards instead."""
    return any(0xE4 <= b <= 0xE9 or 0x30 <= b <= 0x39 for b in raw) or b"\xef\xbc\x90" <= raw[:3] <= b"\xef\xbc\x99"


def _preload_cuda_libs() -> None:
    """ctranslate2 needs cuBLAS and cuDNN; when they come from the nvidia-* pip packages (the `voice-cuda`
    extra) they are not on the loader path, so open them by full path first."""
    import ctypes
    import glob
    import os

    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return
    for base in spec.submodule_search_locations:
        for pattern in ("cublas/lib/libcublasLt.so.*", "cublas/lib/libcublas.so.*", "cudnn/lib/libcudnn*.so.*"):
            for lib in sorted(glob.glob(os.path.join(base, pattern))):
                try:
                    ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass


class Transcriber:
    def __init__(self, model: str = "small", device: str = "auto") -> None:
        self.model_name = model
        self.device_pref = device
        self.device = ""
        self._model = None
        self._no_kanji: list[int] | None = None
        self.last_confidence = 0.0
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            from faster_whisper import WhisperModel

            tries: list[tuple[str, str]] = []
            if self.device_pref in ("auto", "cuda"):
                try:
                    import ctranslate2

                    if ctranslate2.get_cuda_device_count() > 0:
                        _preload_cuda_libs()
                        tries.append(("cuda", "float16"))
                except Exception:  # noqa: BLE001
                    pass
            tries.append(("cpu", "int8"))
            last: Exception | None = None
            for device, compute in tries:
                try:
                    model = WhisperModel(self.model_name, device=device, compute_type=compute)
                    if device == "cuda":  # missing cuDNN/cuBLAS only shows up on the first real call
                        import numpy as np

                        list(model.transcribe(np.zeros(RATE // 2, dtype=np.float32), language="en", beam_size=1)[0])
                    self._model, self.device = model, device
                    return
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    log.warning("speech model on %s failed: %s", device, exc)
            raise RuntimeError(f"could not load the speech model {self.model_name!r}: {last}")

    def _non_kana_token_ids(self) -> list[int]:
        """Tokens to suppress so Whisper spells what it hears in kana, which is what a reading answer is:
        no kanji to guess back into a reading, no digits for numbers."""
        if self._no_kanji is None:
            tok = self._model.hf_tokenizer
            dec = _gpt2_byte_decoder()
            first_special = tok.token_to_id("<|endoftext|>") or tok.get_vocab_size()
            ids = []
            for i in range(first_special):
                piece = tok.id_to_token(i) or ""
                raw = bytes(dec[ch] for ch in piece if ch in dec)
                if raw and _blocks_kana(raw):
                    ids.append(i)
            self._no_kanji = ids
        return self._no_kanji

    def transcribe(self, audio: Any, lang: str, kana_only: bool = False) -> str:
        self.load()
        kwargs: dict[str, Any] = dict(language=lang, beam_size=5, condition_on_previous_text=False, without_timestamps=True,
                                      temperature=0.0, max_new_tokens=32)  # an answer is a word or a short phrase
        if kana_only:
            kwargs["suppress_tokens"] = [-1] + self._non_kana_token_ids()
            kwargs["initial_prompt"] = KANA_PROMPT
        segments, _info = self._model.transcribe(audio, **kwargs)
        segments = list(segments)
        self.last_confidence = min((seg.avg_logprob for seg in segments), default=-9.0)
        # Whisper invents stock phrases ("thank you") for noise; those come with a high no-speech
        # probability or a very low likelihood, so treat them as nothing heard.
        kept = [seg for seg in segments if not (seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.5) and seg.avg_logprob > -1.2]
        return "".join(seg.text for seg in kept).strip()

    def alternatives(self, audio: Any, n: int = 5) -> list[str]:
        """The model's n best kana spellings for a take, best first. One-syllable answers (き/ひ, こ/ご, と/とう)
        are often its second or third guess, so the caller may accept a correct reading found here."""
        self.load()
        from faster_whisper.tokenizer import Tokenizer
        from faster_whisper.transcribe import pad_or_trim

        m = self._model
        tok = Tokenizer(m.hf_tokenizer, m.model.is_multilingual, task="transcribe", language="ja")
        prompt = m.get_prompt(tok, tok.encode(" " + KANA_PROMPT), without_timestamps=True)
        features = pad_or_trim(m.feature_extractor(audio)[:, : m.feature_extractor.nb_max_frames])
        result = m.model.generate(m.encode(features), [prompt], beam_size=max(5, n), num_hypotheses=n, return_scores=True,
                                  suppress_tokens=[-1] + self._non_kana_token_ids(), max_length=len(prompt) + 32)[0]
        out: list[str] = []
        for ids in result.sequences_ids:
            text = tok.decode([i for i in ids if i < tok.eot]).strip()
            if text and text not in out:
                out.append(text)
        return out


# style only (single words, written in kana); deliberately unrelated to any answer
KANA_PROMPT = "たんご。ひらがな。かたかな。よみかた。"

_transcribers: dict[tuple[str, str], Transcriber] = {}
_tlock = threading.Lock()


def get_transcriber(model: str, device: str) -> Transcriber:
    with _tlock:
        key = (model, device)
        if key not in _transcribers:
            _transcribers[key] = Transcriber(model, device)
        return _transcribers[key]


# --------------------------------------------------------------------------- turning speech into an answer

_PUNCT = re.compile(r"[\s。、．，.,!?！？「」『』（）()\[\]…・~〜\"'`:;：；]+")
_O_ROW = set("おこそとのほもよろをごぞどぼぽょ")
_E_ROW = set("えけせてねへめれげぜでべぺ")
_VOWEL_OF = {}
for _row, _v in (("あかさたなはまやらわがざだばぱゃぁ", "あ"), ("いきしちにひみりぎじぢびぴぃ", "い"), ("うくすつぬふむゆるぐずづぶぷゅぅ", "う"),
                 ("えけせてねへめれげぜでべぺぇ", "え"), ("おこそとのほもよろをごぞどぼぽょぉ", "お")):
    for _c in _row:
        _VOWEL_OF[_c] = _v


def to_hiragana(text: str) -> str:
    """Kana as heard: punctuation dropped, katakana folded to hiragana, ー written as the vowel it lengthens."""
    t = _PUNCT.sub("", unicodedata.normalize("NFKC", text))
    out: list[str] = []
    for ch in t:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            ch = chr(o - 0x60)
        if ch == "ー":
            ch = _VOWEL_OF.get(out[-1], "") if out else ""
        if ch:
            out.append(ch)
    while out and out[-1] == "っ":  # a clipped ending, not part of any reading
        out.pop()
    return "".join(out)


def phonetic_key(kana: str) -> str:
    """Spelling differences you cannot hear: おう/おお, えい/ええ, づ/ず, ぢ/じ, を/お."""
    h = to_hiragana(kana).replace("づ", "ず").replace("ぢ", "じ").replace("を", "お")
    out: list[str] = []
    for ch in h:
        if out and ch == "う" and out[-1] in _O_ROW | {"お"}:
            ch = "お"
        elif out and ch == "い" and out[-1] in _E_ROW | {"え"}:
            ch = "え"
        out.append(ch)
    return "".join(out)


def reading_answer(transcript: str, candidates: list[str]) -> str:
    """The transcript as a kana answer. When it sounds exactly like one of the item's readings, use that
    reading's spelling (とーきょー is とうきょう); otherwise keep what was heard."""
    heard = to_hiragana(transcript)
    key = phonetic_key(heard)
    for cand in candidates:
        if phonetic_key(cand) == key:
            return to_hiragana(cand) if "ー" not in cand else cand
    return heard


_NUMBERS = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
            "9": "nine", "10": "ten", "11": "eleven", "12": "twelve", "20": "twenty", "100": "hundred", "1000": "thousand",
            "10000": "ten thousand"}
_HOMOPHONES = [("two", "to", "too"), ("four", "for"), ("eight", "ate"), ("one", "won"), ("sun", "son"), ("sea", "see"), ("eye", "i"),
               ("right", "write"), ("flower", "flour"), ("hair", "hare"), ("deer", "dear"), ("meat", "meet"), ("week", "weak"),
               ("night", "knight"), ("hear", "here"), ("buy", "by", "bye"), ("wood", "would"), ("pair", "pear"), ("tail", "tale")]


def meaning_variants(transcript: str) -> list[str]:
    """The transcript as typed text, then spellings that sound the same (1 → one, for → four)."""
    base = unicodedata.normalize("NFKC", transcript).strip().strip(".,!?;:\"'").strip().lower()
    base = re.sub(r"\s+", " ", base)
    out = [base]
    words = base.replace(",", "").split(" ")
    if base.replace(",", "") in _NUMBERS:
        out.append(_NUMBERS[base.replace(",", "")])
    for i, w in enumerate(words):
        if w in _NUMBERS:
            out.append(" ".join(words[:i] + [_NUMBERS[w]] + words[i + 1:]))
        for group in _HOMOPHONES:
            if w in group:
                out += [" ".join(words[:i] + [alt] + words[i + 1:]) for alt in group if alt != w]
    for article in ("a ", "an ", "the "):
        if base.startswith(article):
            out.append(base[len(article):])
    return list(dict.fromkeys(v for v in out if v))


# --------------------------------------------------------------------------- `wk voice`: try it outside a review


def cli_test(model: str, device: str, input_device: str, silence_ms: int, lang: str) -> int:
    ok, why = available(input_device)
    if not ok:
        print(why, file=sys.stderr)
        return 2
    print(f"recorder: {' '.join(recorder_command(input_device) or [])}")
    print(f"loading speech model {model!r}…", flush=True)
    t0 = time.time()
    tr = get_transcriber(model, device)
    try:
        tr.load()
    except Exception as exc:  # noqa: BLE001
        print(exc, file=sys.stderr)
        return 1
    print(f"ready on {tr.device} in {time.time() - t0:.1f} s")
    langs = ["ja", "en"] if lang == "both" else [lang]
    for lg in langs:
        what = "a Japanese word (it is written back in kana)" if lg == "ja" else "an English word or phrase"
        rec = Recorder(input_device, silence_ms=silence_ms)
        result: list[Any] = []
        th = threading.Thread(target=lambda: result.append(rec.record()), daemon=True)
        th.start()
        t_wait = time.time()
        while not rec.ready and th.is_alive() and time.time() - t_wait < 3:
            time.sleep(0.02)
        print(f"\n● Say {what} now… (stops on silence)", flush=True)
        th.join()
        audio = result[0] if result else None
        if audio is None:
            print(f"  nothing heard{': ' + rec.error if rec.error else ' (no sound above the room noise for 6 s; is the right microphone the default?)'}")
            continue
        t0 = time.time()
        text = tr.transcribe(audio, lg, kana_only=(lg == "ja"))
        shown = to_hiragana(text) if lg == "ja" else (meaning_variants(text) or [""])[0]
        if lg == "ja" and shown:
            others = list(dict.fromkeys(h for h in map(to_hiragana, tr.alternatives(audio)) if h and h != shown))
            if others:
                shown += f"   (also considered: {' '.join(others)})"
        took = f"{len(audio) / RATE:.1f} s of audio, transcribed in {time.time() - t0:.2f} s"
        print(f"  heard: {shown}   ({took})" if shown else f"  sound, but no clear words ({took})")
    return 0
