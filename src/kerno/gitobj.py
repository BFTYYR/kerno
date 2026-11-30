"""Just enough of the git object store to answer "what does HEAD hold at this path?" without starting a process.

Reads loose objects and version-2 pack indexes (with offset and reference deltas) of a SHA-1 repository. Anything else (SHA-256, reftable,
alternates, a truncated pack) raises ``Unreadable``; callers treat that as "cannot tell" and stay quiet.
"""

from __future__ import annotations

import os
import struct
import zlib

_TYPES = {1: b"commit", 2: b"tree", 3: b"blob", 4: b"tag"}


class Unreadable(Exception):
    pass


def blob_id(data: bytes) -> str:
    """The id git gives to a blob with this content."""
    from hashlib import sha1
    return sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def common_dir(gitdir: str) -> str:
    """The directory that holds objects and shared refs (differs from ``gitdir`` in a linked work tree)."""
    try:
        with open(os.path.join(gitdir, "commondir"), "rb") as fh:
            value = fh.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return gitdir
    return os.path.normpath(os.path.join(gitdir, value))


def head_commit(gitdir: str):
    """Hex id of the commit HEAD points at; None on a branch with no commit yet."""
    common = common_dir(gitdir)
    try:
        with open(os.path.join(gitdir, "HEAD"), "rb") as fh:
            head = fh.read().decode("utf-8", errors="replace").strip()
    except OSError as exc:
        raise Unreadable(str(exc))
    if not head.startswith("ref:"):
        return head
    ref = head[4:].strip()
    for base in (gitdir, common):
        try:
            with open(os.path.join(base, ref), "rb") as fh:
                return fh.read().decode("ascii", errors="replace").strip()
        except OSError:
            continue
    try:
        with open(os.path.join(common, "packed-refs"), "rb") as fh:
            for line in fh.read().decode("utf-8", errors="replace").splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        pass
    if os.path.isdir(os.path.join(common, "reftable")):
        raise Unreadable("reftable")
    return None


def _inflate(fh, size_hint: int = 4096) -> bytes:
    stream, out = zlib.decompressobj(), []
    while not stream.eof:
        chunk = fh.read(max(512, min(size_hint, 65536)))
        if not chunk:
            raise Unreadable("truncated object")
        out.append(stream.decompress(chunk))
    return b"".join(out)


def _varint(data: bytes, position: int):
    value = shift = 0
    while True:
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, position


def _apply_delta(base: bytes, delta: bytes) -> bytes:
    _source, position = _varint(delta, 0)
    target, position = _varint(delta, position)
    out = bytearray()
    while position < len(delta):
        command = delta[position]
        position += 1
        if command & 0x80:
            offset = size = 0
            for bit in range(4):
                if command & (1 << bit):
                    offset |= delta[position] << (8 * bit)
                    position += 1
            for bit in range(3):
                if command & (1 << (4 + bit)):
                    size |= delta[position] << (8 * bit)
                    position += 1
            size = size or 0x10000
            out += base[offset:offset + size]
        elif command:
            out += delta[position:position + command]
            position += command
        else:
            raise Unreadable("bad delta")
    if len(out) != target:
        raise Unreadable("delta size mismatch")
    return bytes(out)


class Store:
    def __init__(self, gitdir: str):
        self.objects = os.path.join(common_dir(gitdir), "objects")
        self._packs = None
        self._trees = {}

    # -- lookup ------------------------------------------------------------------------------------------------------------------------------------
    def _indexes(self):
        if self._packs is None:
            folder = os.path.join(self.objects, "pack")
            try:
                names = sorted(n for n in os.listdir(folder) if n.endswith(".idx"))
            except OSError:
                names = []
            self._packs = [os.path.join(folder, n[:-4]) for n in names]
        return self._packs

    @staticmethod
    def _find_in_index(path: str, raw: bytes):
        with open(path, "rb") as fh:
            if fh.read(8) != b"\xfftOc\x00\x00\x00\x02":
                raise Unreadable("pack index version")
            fanout = fh.read(1024)
            low = struct.unpack_from(">I", fanout, (raw[0] - 1) * 4)[0] if raw[0] else 0
            high = struct.unpack_from(">I", fanout, raw[0] * 4)[0]
            total = struct.unpack_from(">I", fanout, 1020)[0]
            while low < high:
                middle = (low + high) // 2
                fh.seek(1032 + middle * 20)
                found = fh.read(20)
                if found == raw:
                    fh.seek(1032 + total * 24 + middle * 4)
                    offset = struct.unpack(">I", fh.read(4))[0]
                    if offset & 0x80000000:
                        fh.seek(1032 + total * 28 + (offset & 0x7FFFFFFF) * 8)
                        offset = struct.unpack(">Q", fh.read(8))[0]
                    return offset
                low, high = (middle + 1, high) if found < raw else (low, middle)
        return None

    def _packed(self, pack: str, offset: int, depth: int = 0):
        if depth > 64:
            raise Unreadable("delta chain too deep")
        with open(pack, "rb") as fh:
            fh.seek(offset)
            byte = fh.read(1)[0]
            kind, size, shift = (byte >> 4) & 7, byte & 15, 4
            while byte & 0x80:
                byte = fh.read(1)[0]
                size |= (byte & 0x7F) << shift
                shift += 7
            if kind == 6:                                   # offset delta
                byte = fh.read(1)[0]
                back = byte & 0x7F
                while byte & 0x80:
                    byte = fh.read(1)[0]
                    back = ((back + 1) << 7) | (byte & 0x7F)
                delta = _inflate(fh, size)
                base_kind, base = self._packed(pack, offset - back, depth + 1)
                return base_kind, _apply_delta(base, delta)
            if kind == 7:                                   # reference delta
                reference = fh.read(20)
                delta = _inflate(fh, size)
                base_kind, base = self.read(reference.hex(), depth + 1)
                return base_kind, _apply_delta(base, delta)
            if kind not in _TYPES:
                raise Unreadable("object type")
            return _TYPES[kind], _inflate(fh, size)

    def read(self, sha: str, depth: int = 0):
        """(type, content) of one object."""
        if len(sha) != 40:
            raise Unreadable("not a SHA-1 id")
        try:
            with open(os.path.join(self.objects, sha[:2], sha[2:]), "rb") as fh:
                data = zlib.decompress(fh.read())
            header, _, body = data.partition(b"\x00")
            return header.split(b" ", 1)[0], body
        except FileNotFoundError:
            pass
        except (OSError, zlib.error) as exc:
            raise Unreadable(str(exc))
        raw = bytes.fromhex(sha)
        try:
            for base in self._indexes():
                offset = self._find_in_index(base + ".idx", raw)
                if offset is not None:
                    return self._packed(base + ".pack", offset, depth)
        except (OSError, IndexError, struct.error, zlib.error, ValueError) as exc:
            raise Unreadable(str(exc))
        raise Unreadable("object not found")

    # -- trees -------------------------------------------------------------------------------------------------------------------------------------
    def _tree(self, sha: str) -> dict:
        cached = self._trees.get(sha)
        if cached is None:
            kind, data = self.read(sha)
            if kind != b"tree":
                raise Unreadable("not a tree")
            cached, position = {}, 0
            while position < len(data):
                space = data.index(b" ", position)
                end = data.index(b"\x00", space)
                cached[data[space + 1:end].decode("utf-8", errors="replace")] = (data[position:space], data[end + 1:end + 21].hex())
                position = end + 21
            self._trees[sha] = cached
        return cached

    def root_tree(self, commit: str) -> str:
        kind, data = self.read(commit)
        if kind != b"commit" or not data.startswith(b"tree "):
            raise Unreadable("not a commit")
        return data[5:45].decode("ascii")

    def blob_at(self, tree: str, path: str):
        """Blob id recorded for ``path`` under ``tree``; None when the path is not there."""
        parts = path.split("/")
        for number, part in enumerate(parts):
            entry = self._tree(tree).get(part)
            if entry is None:
                return None
            mode, sha = entry
            if number == len(parts) - 1:
                return sha
            if mode != b"40000":
                return None
            tree = sha
        return None


def staged(gitdir: str, entries) -> list:
    """Of ``(path, index blob id)`` pairs, those whose index content differs from HEAD (that is: what a commit would newly record)."""
    commit = head_commit(gitdir)
    if commit is None:
        return list(entries)
    store = Store(gitdir)
    root = store.root_tree(commit)
    return [(path, sha) for path, sha in entries if store.blob_at(root, path) != sha]
