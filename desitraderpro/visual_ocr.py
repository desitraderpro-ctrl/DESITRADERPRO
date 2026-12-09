"""Local Windows OCR for a freshly captured viewport; no network/model calls."""
import atexit
import json
import os
import queue
import subprocess
import tempfile
import threading
from pathlib import Path

WINDOWS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $taskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await-OcrOperation($operation, $resultType) {
        $taskOperation = $taskMethod.MakeGenericMethod($resultType).Invoke($null, @($operation))
        if (-not $taskOperation.Wait(5000)) { throw 'OCR_OPERATION_TIMEOUT' }
        return $taskOperation.Result
    }
    $taskEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $taskEngine) {
        @{available=$false; error_code='WINDOWS_OCR_LANGUAGE_UNAVAILABLE'; text=''} | ConvertTo-Json -Compress
        exit 0
    }
    $taskFile = Await-OcrOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:DTP_OCR_IMAGE)) ([Windows.Storage.StorageFile])
    $taskStream = Await-OcrOperation ($taskFile.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $taskDecoder = Await-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($taskStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $taskBitmap = Await-OcrOperation ($taskDecoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try {
            $taskResult = Await-OcrOperation ($taskEngine.RecognizeAsync($taskBitmap)) ([Windows.Media.Ocr.OcrResult])
            $taskLines = @($taskResult.Lines | Select-Object -First 300 | ForEach-Object {
                $taskWords = @($_.Words | Select-Object -First 100 | ForEach-Object {
                    @{text=$_.Text; bounds=@{x=$_.BoundingRect.X; y=$_.BoundingRect.Y;
                      width=$_.BoundingRect.Width; height=$_.BoundingRect.Height}}
                })
                @{words=$taskWords}
            })
            @{available=$true; text=$taskResult.Text; language=$taskEngine.RecognizerLanguage.LanguageTag;
              lines=$taskLines} | ConvertTo-Json -Compress -Depth 6
        } finally { $taskBitmap.Dispose() }
    } finally { $taskStream.Dispose() }
} catch {
    @{available=$false; error_code='WINDOWS_OCR_FAILED'; text=''} | ConvertTo-Json -Compress
}
"""

class _OCRWorker:
    """One local recognizer process per capture thread; no GUI or network access."""
    def __init__(self):
        script = ("while ($null -ne ($dtpRequest = [Console]::ReadLine())) { "
                  "$env:DTP_OCR_IMAGE = $dtpRequest; & {" +
                  WINDOWS_OCR_SCRIPT.replace('exit 0', 'return') + "} }")
        self.process = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace', bufsize=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.responses: queue.Queue[str | None] = queue.Queue(maxsize=4)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            assert self.process.stdout is not None
            for line in self.process.stdout:
                self.responses.put_nowait(line)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            try:
                self.responses.put_nowait(None)
            except queue.Full:
                pass

    def recognize(self, path, timeout):
        assert self.process.stdin is not None
        if self.process.poll() is not None:
            raise OSError('OCR_WORKER_EXITED')
        self.process.stdin.write(str(path)+'\n')
        self.process.stdin.flush()
        response = self.responses.get(timeout=timeout)
        if response is None:
            raise OSError('OCR_WORKER_EXITED')
        return json.loads(response.lstrip('\ufeff'))

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()


_local = threading.local()
_workers: list[_OCRWorker] = []
_worker_lock = threading.Lock()


def shutdown_ocr_workers():
    with _worker_lock:
        for worker in _workers:
            worker.close()
        _workers.clear()


atexit.register(shutdown_ocr_workers)


def read_viewport(png: bytes, timeout: float = 4.5) -> dict:
    """Process this call's fresh PNG locally, then discard it."""
    if os.name != "nt":
        return {"available": False, "error_code": "WINDOWS_OCR_UNAVAILABLE", "text": ""}
    if not png or len(png) > 8 * 1024 * 1024:
        return {"available": False, "error_code": "OCR_IMAGE_INVALID", "text": ""}
    with tempfile.TemporaryDirectory(prefix="dtp-live-ocr-") as temporary:
        image = Path(temporary) / "viewport.png"
        image.write_bytes(png)
        try:
            worker = getattr(_local, 'worker', None)
            if worker is None or worker.process.poll() is not None:
                worker = _OCRWorker()
                _local.worker = worker
                with _worker_lock:
                    _workers.append(worker)
            value = worker.recognize(image.resolve(), timeout)
            if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                raise ValueError("Invalid OCR result")
            value["text"] = value["text"][:16000]
            return value
        except (OSError, ValueError, queue.Empty):
            worker = getattr(_local, 'worker', None)
            if worker:
                worker.close()
                with _worker_lock:
                    if worker in _workers:
                        _workers.remove(worker)
            _local.worker = None
            return {"available": False, "error_code": "WINDOWS_OCR_FAILED_OR_TIMED_OUT", "text": ""}
