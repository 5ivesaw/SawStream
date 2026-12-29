"""Full-duplex mpv IPC on Windows. Keep reads independent of command writes."""

import contextlib
import ctypes

import pywintypes
import win32event
import win32file


@contextlib.contextmanager
def pipe_errors():
    # pywintypes.error is not an OSError. Normalize it for startup retries
    # and the shared socket disconnect handling in HeadlessMPV.
    try:
        yield
    except pywintypes.error as exc:
        raise OSError(exc.winerror, exc.strerror) from exc


class NamedPipe:
    @pipe_errors()
    def __init__(self, path):
        self.handle = win32file.CreateFile(
            path, win32file.GENERIC_READ | win32file.GENERIC_WRITE, 0, None,
            win32file.OPEN_EXISTING, win32file.FILE_FLAG_OVERLAPPED, None,
        )

    @pipe_errors()
    def _transfer(self, operation, data):
        ov = pywintypes.OVERLAPPED()
        ov.hEvent = win32event.CreateEvent(None, True, False, None)
        _, buffer = operation(self.handle, data, ov)
        count = win32file.GetOverlappedResult(self.handle, ov, True)
        return count, buffer

    def sendall(self, data):
        while data:
            count, _ = self._transfer(win32file.WriteFile, data)
            if not count:
                raise BrokenPipeError()
            data = data[count:]

    def makefile(self, mode):
        return contextlib.nullcontext(self)

    def __iter__(self):
        pending = b""
        while True:
            count, block = self._transfer(win32file.ReadFile, 65536)
            if not count:
                return
            lines = (pending + bytes(block[:count])).split(b"\n")
            pending = lines.pop()
            yield from lines

    @pipe_errors()
    def shutdown(self, how):
        ctypes.windll.kernel32.CancelIoEx(ctypes.c_void_p(int(self.handle)), None)

    @pipe_errors()
    def close(self):
        self.handle.Close()
