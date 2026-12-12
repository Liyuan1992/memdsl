"""Logical source names and their resolved targets in authority fingerprints."""

import hashlib
import os
import sys
from functools import lru_cache


def path_label(path, roots):
    for index, root in enumerate(roots):
        try:
            if os.path.commonpath([path, root]) != root:
                continue
        except ValueError:
            continue
        relative = os.path.relpath(path, root).replace(os.sep, "/")
        return f"root-{index}/{relative}"
    location = hashlib.sha256(os.path.normcase(path).encode("utf-8")).hexdigest()
    return f"external-schema/{location}"


class SourceBindings(dict):
    """Record aliases alongside the existing deduplicated target inventory."""

    def resolve(self, path):
        return self.record(path, os.path.realpath(path))

    def record(self, path, real):
        if real != path:
            logical = os.path.abspath(path)
            if os.path.normcase(logical) != os.path.normcase(real):
                self[logical] = real
        return real

    def entries(self, paths):
        if not self:
            return []
        explicit = {os.path.normcase(path) for path in paths if not os.path.isdir(path)}
        by_key = {}
        for path in paths:
            root = os.path.dirname(path) if os.path.normcase(path) in explicit else path
            by_key.setdefault(os.path.normcase(root), root)
        # Prefer the deepest configured root: outer/Inner and OUTER/INNER
        # enumerate the exact same binding when both roots are requested.
        roots = [by_key[key] for key in sorted(by_key, key=lambda k: (-len(k), k))]
        physical = [os.path.realpath(root) for root in roots]

        def label(path, *, target=False):
            for i, root in enumerate(roots):
                if _beneath(path, root):
                    relative = os.path.relpath(path, root)
                    if not target and os.path.normcase(path) in explicit:
                        relative = os.path.normcase(relative)
                    return f"root-{i}/" + relative.replace(os.sep, "/")
            if target:
                for i, bound in enumerate(physical):
                    if _beneath(path, bound):
                        # A directory root may itself be a relative symlink.
                        # Bind its target relative to the logical root's fixed
                        # parent, so a relocated tree retains its identity and
                        # two sibling targets with identical contents differ.
                        try:
                            relative = os.path.relpath(path, os.path.dirname(roots[i]))
                        except ValueError:  # target on a different drive
                            break
                        return f"bound-root-{i}/" + relative.replace(os.sep, "/")
            return path_label(path, ())

        pairs = {(label(name), label(resolved, target=True)) for name, resolved in self.items()}
        return [{"alias": alias, "target": target} for alias, target in sorted(pairs)]


def _beneath(path, root):
    try:
        return os.path.normcase(os.path.commonpath([path, root])) == os.path.normcase(root)
    except ValueError:
        return False


def source_directories(root, *, parallel_reads=False):
    """Visit every source directory. File names may be filtered to .mem."""
    reader = _windows_directory_reader() if parallel_reads else None
    if reader is None:
        yield from os.walk(root)
        return
    sys.audit("os.walk", root, True, None, False)
    pending = [root]
    while pending:
        parent = pending.pop()
        try:
            # Opening the ordinary iterator keeps Python's permission audit in
            # front of the native read. Reuse it when the driver cannot supply
            # an ordinary listing, without issuing a second scandir event.
            with os.scandir(parent) as entries:
                try:
                    listing = reader(parent)
                except Exception:
                    # A host audit hook may reject ctypes with its own exception.
                    # The separately authorized scandir iterator remains usable.
                    listing = None
                if listing is None:
                    dirs, names = [], []
                    for entry in entries:
                        try:
                            directory = entry.is_dir()
                        except OSError:
                            directory = False
                        (dirs if directory else names).append(entry.name)
                    listing = dirs, names
        except OSError:
            continue  # os.walk discards any partial listing on read failure.
        dirs, names = listing
        yield parent, dirs, names
        for child in reversed(dirs):
            path = os.path.join(parent, child)
            if not os.path.islink(path):
                pending.append(path)


@lru_cache(maxsize=1)
def _windows_directory_reader():
    """Bind the Windows bulk directory API once; listings/handles are per call."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import struct

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        fetch = kernel.GetFileInformationByHandleEx
        close = kernel.CloseHandle
    except Exception:  # ctypes binding is optional, including under host audit policies.
        return None
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    fetch.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    fetch.restype = wintypes.BOOL
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # FILE_FULL_DIR_INFO fields: NextEntryOffset, FileAttributes, FileNameLength.
    header = struct.Struct("<I52xII4x")
    suffix = ".mem".encode("utf-16-le")

    def parse_page(data):
        dirs, names = [], []
        offset = 0
        while offset + header.size <= len(data):
            advance, attributes, length = header.unpack_from(data, offset)
            start = offset + header.size
            end = start + length
            if (not length or end > len(data) or length % 2 or attributes & 0x400
                    or advance and (advance % 8 or advance < header.size + length)):
                return None
            directory = attributes & 0x10
            if directory or data.endswith(suffix, start, end):
                name = data[start:end].decode("utf-16-le", "surrogatepass")
                if any(char in name for char in ("/", "\\", "\0")):
                    return None
                if name not in (".", ".."):
                    (dirs if directory else names).append(name)
            if not advance:
                break
            offset += advance
        else:
            return None
        return tuple(dirs), tuple(names)

    # Each request still reads every page. Only exact, immutable repeated
    # pages of a multi-page directory can reuse their pure decoding.
    cached_page = lru_cache(maxsize=128)(parse_page)

    def read_directory(folder):
        # FILE_LIST_DIRECTORY; share read/write/delete; OPEN_EXISTING; BACKUP_SEMANTICS.
        handle = create(folder, 1, 7, None, 3, 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            return None
        dirs, names = [], []
        try:
            decode = parse_page  # single-page directories do not populate the cache
            page = ctypes.create_string_buffer(32768)
            while fetch(handle, 14, page, len(page)):  # FileFullDirectoryInfo
                data = page.raw
                records = decode(data)
                decode = cached_page
                if records is None:
                    return None
                dirs.extend(records[0])
                names.extend(records[1])
            return (dirs, names) if ctypes.get_last_error() == 18 else None  # ERROR_NO_MORE_FILES
        finally:
            close(handle)

    return read_directory
