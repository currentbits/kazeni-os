"""Local voice processes for Kitsu. Audio and transcripts travel through pipes."""
import io
import os
from pathlib import Path
import shutil
import wave

from PySide6 import QtCore as C

RATE = 16000
SECONDS = 15
PCM_LIMIT = RATE * 2 * SECONDS
MIN_PCM = RATE * 2 // 4
TRANSCRIPT_LIMIT = 16384
RECOGNITION_MS = 45000
PLAYBACK_MS = 60000
SPEECH_LIMIT = 1200
RECORDER_MISSING = "Dictation needs PipeWire audio tools (pipewire-audio)."


def executable(name):
    return shutil.which(name)


def recording_problem(model, recorder=None):
    if not (recorder or executable("pw-record")):
        return RECORDER_MISSING
    if not executable("whisper-cli"):
        return "Dictation needs the whisper-cpp package."
    try:
        if model and Path(model).is_file() and os.access(model, os.R_OK):
            return ""
    except (OSError, ValueError):
        pass
    return "Choose a readable local Whisper model for dictation."


def _wav(pcm):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm[:len(pcm) - len(pcm) % 2])
    return data.getvalue()


class Voice(C.QObject):
    phase_changed = C.Signal(str)
    status = C.Signal(str)
    transcript = C.Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.phase = ""
        self.process = None
        self.output = bytearray()
        self.model = ""
        self.timer = C.QTimer(self, singleShot=True)
        self.timer.setTimerType(C.Qt.PreciseTimer)
        self.timer.timeout.connect(self._timeout)

    def _phase(self, phase):
        self.phase = phase
        self.phase_changed.emit(phase)

    def _start(self, phase, program, args, timeout, data=None):
        process = C.QProcess(self)
        self.process = process
        flags = C.QProcess.UnixProcessFlag
        if hasattr(flags, "DisableCoreDumps"):
            process.setUnixProcessParameters(flags.DisableCoreDumps)
        process.setStandardErrorFile(C.QProcess.nullDevice())
        if phase == "speaking":
            process.setStandardOutputFile(C.QProcess.nullDevice())
        else:
            process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.errorOccurred.connect(lambda error: self._error(process, error))
        process.finished.connect(lambda code, status: self._finished(process, code, status))
        if data is not None:
            def write_input():
                if self.process is process:
                    process.write(data)
                    process.closeWriteChannel()
            process.started.connect(write_input)
        else:
            process.setStandardInputFile(C.QProcess.nullDevice())
        self._phase(phase)
        self.timer.start(timeout)
        process.start(program, args)

    def record(self, model):
        recorder = executable("pw-record")
        problem = recording_problem(model, recorder) if recorder else RECORDER_MISSING
        if problem:
            self.status.emit(problem)
            return False
        self.cancel()
        self.model = model
        self.status.emit("Recording… Release to transcribe. Up to 15 seconds.")
        self._start("recording", recorder,
                    ["--raw", "--rate=16000", "--channels=1", "--format=s16",
                     "--media-role=Communication", "--latency=20ms",
                     f"--sample-count={RATE * SECONDS}", "-"], SECONDS * 1000)
        return True

    def release(self):
        if self.phase != "recording":
            return
        self._phase("stopping")
        self.status.emit("Finishing recording…")
        self.timer.start(1000)
        if self.process.state() == C.QProcess.Running:
            self.process.terminate()
        else:
            self.cancel("No audio captured. Hold the button while speaking.")

    def speak(self, text):
        program = executable("espeak-ng")
        if not program:
            self.status.emit("Reading replies aloud needs the espeak-ng package.")
        elif not self.phase or self.phase == "speaking":
            self.cancel()
            self.status.emit("Reading Kitsu’s reply aloud…")
            self._start("speaking", program, ["--stdin", "-b", "1"], PLAYBACK_MS,
                        text[:SPEECH_LIMIT].encode("utf-8"))

    def cancel(self, note=""):
        self.timer.stop()
        process, self.process = self.process, None
        self.output.clear()
        self.model = ""
        if process is not None and process.state() != C.QProcess.NotRunning:
            process.kill()
        if self.phase:
            self._phase("")
        self.status.emit(note)

    def _read(self, process):
        data = bytes(process.readAllStandardOutput())
        if process is not self.process:
            return
        limit = PCM_LIMIT if self.phase in ("recording", "stopping") else TRANSCRIPT_LIMIT
        remaining = limit - len(self.output)
        self.output.extend(data[:remaining])
        if len(data) > remaining:
            if self.phase == "recording":
                self.release()
            elif self.phase == "transcribing":
                self.cancel("The speech recognizer returned too much text.")

    def _error(self, process, error):
        if error == C.QProcess.FailedToStart:
            self._finished(process, 1, C.QProcess.CrashExit)
        elif error == C.QProcess.WriteError and self.process is process:
            self.cancel("The local voice process could not read its input.")

    def _finished(self, process, code, status):
        process.deleteLater()
        if self.process is not process:
            return
        if self.phase != "speaking":
            self._read(process)
        if self.process is not process:
            return
        phase = self.phase
        output = bytes(self.output)
        model = self.model
        self.process = None
        self.output.clear()
        self.model = ""
        self.timer.stop()
        # PipeWire exits with status 1 when SIGTERM stops capture before its
        # stream drains. The bytes already written are still valid raw PCM.
        released = phase == "stopping" and code == 1
        if status != C.QProcess.NormalExit or (code and not released):
            note = {
                "recording": "Could not capture audio. Check the default PipeWire microphone.",
                "stopping": "Could not capture audio. Check the default PipeWire microphone.",
                "transcribing": "Transcription failed. Check the local Whisper model.",
                "speaking": "Could not read the reply aloud. Check the audio output.",
            }[phase]
            self.cancel(note)
        elif phase in ("recording", "stopping"):
            if len(output) < MIN_PCM or not any(output):
                self.cancel("No audio captured. Check the microphone or speak for longer.")
                return
            program = executable("whisper-cli")
            if not program:
                self.cancel("Dictation needs the whisper-cpp package.")
                return
            self.status.emit("Transcribing on this computer…")
            self._start("transcribing", program,
                        ["--model", model, "--file", "-", "--language", "en", "--no-gpu",
                         "--threads", "4", "--no-prints", "--no-timestamps", "--suppress-nst",
                         "--output-txt", "--output-file", "-"],
                        RECOGNITION_MS, _wav(output))
        elif phase == "transcribing":
            self.cancel()
            self.transcript.emit(output.decode("utf-8", errors="replace"))
        else:
            self.cancel()

    def _timeout(self):
        if self.phase == "recording":
            self.release()
        else:
            note = {
                "stopping": "The microphone did not stop in time. Recording discarded.",
                "transcribing": "Local transcription timed out. Try a shorter recording or a smaller model.",
                "speaking": "Reading the reply aloud timed out.",
            }.get(self.phase, "")
            self.cancel(note)
