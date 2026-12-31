"""NODAL v1 chunked file protocol, independent of the transport and desktop."""
import base64
import hashlib
import os
from pathlib import Path
import tempfile
import time

CHUNK = 512 * 1024
MAX_SIZE = 2**40


def encode(chunk):
    return base64.b64encode(chunk).decode("ascii")


def decode(value):
    if len(value) > 4 * ((CHUNK + 2) // 3):
        raise ValueError("Chunk exceeds protocol limit")
    data = base64.b64decode(value, validate=True)
    if not data or len(data) > CHUNK:
        raise ValueError("Invalid chunk length")
    return data


class Receiver:
    def __init__(self, destination, size, resume=None):
        if type(size) is not int or not 0 <= size <= MAX_SIZE:
            raise ValueError("Invalid file size")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination.name)
        self.path = destination
        self.size = size
        self.offset = 0
        self.hash = hashlib.sha256()
        self.resume = resume
        self.finished = False
        if resume is None:
            self.file = tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".nodal-", delete=False)
        else:
            import fcntl
            if not isinstance(resume, str) or len(resume) != 64 or any(c not in "0123456789abcdef" for c in resume):
                raise ValueError("Invalid transfer digest")
            folder = destination.parent / ".nodal-partials"
            folder.mkdir(mode=0o700, exist_ok=True)
            if folder.is_symlink():
                raise ValueError("Invalid partial folder")
            token = hashlib.sha256(f"{destination.name}:{size}:{resume}".encode()).hexdigest()
            path = folder / token
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            self.file = os.fdopen(fd, "r+b")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if os.fstat(fd).st_size > size:
                    raise ValueError("Invalid partial length")
                while data := self.file.read(CHUNK):
                    self.hash.update(data)
                    self.offset += len(data)
            except Exception:
                self.file.close()
                raise
            self.partial = path

    def add(self, offset, value):
        data = decode(value)
        if offset != self.offset or self.offset + len(data) > self.size:
            raise ValueError("Invalid chunk offset")
        self.file.write(data)
        self.hash.update(data)
        self.offset += len(data)
        return self.offset

    def finish(self, digest):
        if self.resume and self.resume != digest:
            raise ValueError("Transfer identity changed")
        if self.size != self.offset or digest != self.hash.hexdigest():
            raise ValueError("File integrity verification failed")
        self.file.flush()
        os.fsync(self.file.fileno())
        os.link(self.partial if self.resume else self.file.name, self.path)
        self.finished = True
        self.file.close()
        return {"bytes": self.offset, "sha256": digest}

    def close(self):
        self.file.close()
        if self.resume:
            if self.finished:
                self.partial.unlink(missing_ok=True)
        else:
            Path(self.file.name).unlink(missing_ok=True)


class Transfer:
    def __init__(self, resolve):
        self.resolve = resolve
        self.sink = self.source = None
        self.offset = 0

    def handle(self, message):
        action = message["action"]
        if action in ("file-begin", "file-open"):
            self.close()
            target = self.resolve(message["name"])
            if action == "file-begin":
                self.sink = Receiver(target, message["size"], message.get("resume"))
                return {"offset": self.sink.offset, "prefix": self.sink.hash.hexdigest()}
            self.source = target.open("rb")
            self.hash = hashlib.sha256()
            self.offset = 0
            size = os.fstat(self.source.fileno()).st_size
            offset = message.get("resume", 0)
            if type(offset) is not int or not 0 <= offset <= size:
                raise ValueError("Invalid resume offset")
            while self.offset < offset:
                chunk = self.source.read(min(CHUNK, offset-self.offset))
                if not chunk:
                    raise ValueError("Source changed")
                self.hash.update(chunk)
                self.offset += len(chunk)
            return {"size": size, "offset": self.offset, "prefix": self.hash.hexdigest()}
        if action == "file-add" and self.sink:
            return {"offset": self.sink.add(message["offset"], message["data"])}
        if action == "file-finish" and self.sink:
            result = self.sink.finish(message["sha256"])
            self.close()
            return result
        if action == "file-read" and self.source:
            if message["offset"] != self.offset:
                raise ValueError("Invalid read offset")
            data = self.source.read(CHUNK)
            self.offset += len(data)
            self.hash.update(data)
            if not data:
                result = {"bytes": self.offset, "sha256": self.hash.hexdigest()}
                self.close()
                return result
            return {"data": encode(data), "offset": self.offset}
        raise ValueError("No matching file transfer")

    def close(self):
        if self.sink:
            self.sink.close()
            self.sink = None
        if self.source:
            self.source.close()
            self.source = None


def upload(channel, path, progress):
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        expected = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        response = channel.request("file-begin", name=path.name, size=size, resume=expected)
        digest = hashlib.sha256()
        offset = response["offset"]
        if type(offset) is not int or not 0 <= offset <= size:
            raise ValueError("Invalid remote offset")
        remaining = offset
        while remaining:
            chunk = source.read(min(remaining, CHUNK))
            if not chunk:
                raise ValueError("Input changed")
            digest.update(chunk)
            remaining -= len(chunk)
        if offset and digest.hexdigest() != response.get("prefix"):
            raise ValueError("Partial upload checksum mismatch")
        if offset:
            progress(offset, size)
        while chunk := source.read(CHUNK):
            reply = channel.request("file-add", offset=offset, data=encode(chunk))
            digest.update(chunk)
            offset += len(chunk)
            if reply["offset"] != offset:
                raise ValueError("Agent acknowledged an unexpected offset")
            progress(offset, size)
        if digest.hexdigest() != expected:
            raise ValueError("Input changed during upload")
        result = channel.request("file-finish", sha256=expected)
        if result["sha256"] != digest.hexdigest() or result["bytes"] != size:
            raise ValueError("Upload verification failed")
        return result


def download(channel, name, path, progress):
    """Resume only a verified prefix of the current source. The final name is published atomically."""
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise FileExistsError(path.name)
    token = hashlib.sha256((str(path.resolve()) + "\0" + name).encode()).hexdigest()
    partial = path.parent / (".nodal-" + token + ".part")
    if partial.is_symlink():
        raise ValueError("Invalid partial file")
    with partial.open("a+b") as stream:
        offset = stream.tell()
        stream.seek(0)
        digest = hashlib.sha256()
        while chunk := stream.read(CHUNK):
            digest.update(chunk)
        reply = channel.request("file-open", name=name, resume=offset)
        size = reply["size"]
        if offset and reply.get("offset") != offset:
            # Older agents start from byte zero.
            stream.seek(0)
            stream.truncate()
            offset = 0
            digest = hashlib.sha256()
        elif offset and reply.get("prefix") != digest.hexdigest():
            raise ValueError("Source changed since the interrupted download")
        if offset:
            progress(offset, size)
        while True:
            reply = channel.request("file-read", offset=offset)
            if "sha256" in reply:
                if reply["bytes"] != size or offset != size or reply["sha256"] != digest.hexdigest():
                    raise ValueError("Download integrity verification failed")
                stream.flush()
                os.fsync(stream.fileno())
                break
            chunk = decode(reply["data"])
            if offset + len(chunk) > size or reply["offset"] != offset + len(chunk):
                raise ValueError("Unexpected download offset")
            stream.write(chunk)
            digest.update(chunk)
            offset += len(chunk)
            progress(offset, size)
    os.link(partial, path)
    partial.unlink()
    return {"bytes": size, "sha256": digest.hexdigest()}
