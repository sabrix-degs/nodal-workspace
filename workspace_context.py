"""Session-scoped references. Never feed clipboard, filenames or window titles into a model."""
import time
from pathlib import Path
import re
import psutil
import win32gui
import win32process
import win32clipboard as clipboard
import win32con

EXTRA = {
    "devices": r"(?:show|list|check) (?:my |the )?connected (?:devices|computers|laptops)",
    "clipboard": r"(?:show|check|describe) (?:my |the )?clipboard",
    "current": r"(?:what is|show|identify) (?:the )?(?:application|app) (?:i am|i'm) (?:currently )?using",
    "selection": r"(?:show|describe|identify) (?:my |the )?selected (?:files?|images?)",
    "render": r"render (?:this|that|the selected) (?:scene|blend file|project)",
    "video": r"(?:transcode|convert) (?:this|that|the selected) (?:video|clip)",
}
IMAGE_TYPES = {".png", ".jpeg", ".jpg", ".webp"}


def normalize(text):
    text = text.strip().replace("’", "'").rstrip("।")
    if re.match(r"create (?:a )?text document", text, re.I):
        return text
    text = re.sub(r"\b(?:dono|donon) (?:laptops?|computers?|devices?) (?:ka|ki) (?:status|usage) (?:dikhao|dikhaao|batao)\b",
                  "show connected devices", text, flags=re.I)
    text = re.sub(r"\b(?:hp|एचपी) (?:pe|par|पर|पे) (?:chrome|क्रोम) (?:kholo|open karo|खोलो)\b",
                  "open chrome on HP", text, flags=re.I)
    text = re.sub(r"\b(?:is|इस) (?:image|photo|file) (?:ko|को) (?:hp|एचपी) (?:pe|par|पर|पे) (?:bhejo|send karo|भेजो)\b",
                  "transfer this selected image to HP", text, flags=re.I)
    text = re.sub(r"\b(?:aur phir|aur|phir)\b", "then", text, flags=re.I)
    text = re.sub(r"\b(?:isko|use|usko) open karo\b", "open the transferred image", text, flags=re.I)
    text = re.sub(r"\b(?:is|us) image ko process karo\b", "process that image", text, flags=re.I)
    text = re.sub(r"\b(?:mera|meri) clipboard (?:hp|other laptop) (?:pe|par) (?:copy karo|bhejo)\b",
                  "copy my clipboard to HP", text, flags=re.I)
    text = re.sub(r"\b(?:current|running) compute job cancel karo\b", "cancel current compute job", text, flags=re.I)
    text = re.sub(r"\b(?:my|the) other (?:computer|laptop|device)\b", "HP", text, flags=re.I)
    text = re.sub(r"\b(?:copy|send|transfer) (?:this|that|the selected|these selected|these) "
                  r"(?:image|picture|file|files|images) to (?:my |the )?hp\b",
                  "transfer this selected image to HP", text, flags=re.I)
    text = re.sub(r"\bopen (?:it|that (?:image|file)|this image|the image)\b",
                  "open the transferred image", text, flags=re.I)
    text = re.sub(r"\bprocess (?:this image|that image|these images|the selected images)\b"
                  r"(?! using)", "process these images using the most efficient available hardware", text, flags=re.I)
    return text


def application(hwnd):
    if not hwnd or not win32gui.IsWindow(hwnd):
        raise ValueError("The previous window is no longer available")
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    return psutil.Process(pid).name()


def selected(hwnd):
    import win32com.client
    if not hwnd or not win32gui.IsWindow(hwnd):
        return ()
    for window in win32com.client.Dispatch("Shell.Application").Windows():
        if int(window.HWND) == hwnd and application(hwnd).lower() == "explorer.exe":
            return tuple(Path(item.Path) for item in window.Document.SelectedItems())
    return ()


def checked(paths):
    files = tuple(Path(p) for p in paths)
    if not files or len(files) > 64:
        raise ValueError("Select 1 to 64 files in Explorer or use Select files")
    for path in files:
        if not path.is_absolute() or str(path).startswith(("\\\\", "//")) or path.is_symlink() or not path.is_file():
            raise ValueError("Select regular local files")
    return files


def clipboard_type():
    clipboard.OpenClipboard()
    try:
        for fmt, label in ((win32con.CF_HDROP,"Files"), (win32con.CF_UNICODETEXT,"Text"),
                           (win32con.CF_DIB,"Image"), (win32con.CF_BITMAP,"Image")):
            if clipboard.IsClipboardFormatAvailable(fmt):
                return label
        return "Empty or unsupported"
    finally:
        clipboard.CloseClipboard()


class Context:
    def __init__(self):
        self.hwnd = None
        self.picked = ()
        self.previous = ()
        self.when = 0
        self.last_job = None
        self.last_transfer = None

    def files(self, text):
        reference = re.search(r"\b(?:that|those|same|previous)\b", text, re.I)
        if reference and time.monotonic() - self.when < 900 and self.previous:
            return checked(self.previous)
        return checked(self.picked or selected(self.hwnd))

    def remember(self, paths):
        self.previous = tuple(paths)
        self.when = time.monotonic()
        self.picked = ()

