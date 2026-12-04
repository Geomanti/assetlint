"""GLB container and glTF 2.0 accessor decoding — standard library only.

The container is the part of glTF 2.0 the spec defines byte by byte
(https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#binary-gltf-layout):

    header   magic 'glTF' | version 2 | total length
    chunk    length | type | data, padded so every chunk starts on a 4-byte boundary
             JSON chunk is padded with spaces (0x20), BIN with zeros (0x00)

Accessors are decoded lazily. `parse()` reads the container and the JSON only: a
200 MB asset is a container plus a JSON chunk, and nothing in a check needs the
other 199 MB decoded to know it is there. `Accessor.values()` is where bytes
become numbers, and it is called only for the accessors a check actually reads.
"""
from __future__ import annotations

import base64
import json
import struct
import sys
from array import array
from pathlib import Path

GLB_MAGIC = b"glTF"
GLB_VERSION = 2
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942

# componentType -> (struct code, byte size, normalization divisor or None)
COMPONENT_TYPES = {
    5120: ("b", 1, 127.0),
    5121: ("B", 1, 255.0),
    5122: ("h", 2, 32767.0),
    5123: ("H", 2, 65535.0),
    5125: ("I", 4, 4294967295.0),
    5126: ("f", 4, None),
}
TYPE_COMPONENTS = {
    "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16,
}
COMPONENT_TYPE_IDS = {v[0]: k for k, v in COMPONENT_TYPES.items()}


def normalize_component(value, component_type: int):
    """Apply glTF normalized-integer conversion, including signed -1 clamping."""
    divisor = COMPONENT_TYPES[component_type][2]
    if not divisor:
        return value
    converted = value / divisor
    return max(-1.0, converted) if component_type in (5120, 5122) else converted


class GltfError(ValueError):
    """The file is not a GLB this decoder can read. Carries the byte offset when there is one."""

    def __init__(self, message: str, offset: int | None = None):
        self.offset = offset
        super().__init__(f"{message} (offset {offset})" if offset is not None else message)


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


class Accessor:
    """One glTF accessor, decoded on first use.

    `values()` returns a flat list of numbers (row-major, component-interleaved),
    which is what the geometry code wants: it indexes `i * components + c`
    instead of allocating a tuple per vertex.
    """

    def __init__(self, doc: "Gltf", index: int, spec: dict):
        self.doc = doc
        self.index = index
        self.spec = spec
        self.component_type = int(spec.get("componentType", 0))
        self.type = spec.get("type", "SCALAR")
        self.count = int(spec.get("count", 0))
        self.normalized = bool(spec.get("normalized", False))
        self.byte_offset = int(spec.get("byteOffset", 0))
        if self.component_type not in COMPONENT_TYPES:
            raise GltfError(f"accessor {index}: unknown componentType {self.component_type}")
        if self.type not in TYPE_COMPONENTS:
            raise GltfError(f"accessor {index}: unknown type {self.type!r}")
        self.components = TYPE_COMPONENTS[self.type]
        self._values: list[float] | list[int] | None = None

    # -- decoding ---------------------------------------------------------
    def _read_raw(self) -> list:
        code, size, _divisor = COMPONENT_TYPES[self.component_type]
        spec = self.spec
        view_index = spec.get("bufferView")
        if view_index is None:
            # The spec allows an accessor with no bufferView: every element is zero,
            # and a sparse block may then replace some of them.
            raw = [0] * (self.count * self.components)
            return self._apply_sparse(raw)
        views = self.doc.json.get("bufferViews") or []
        if not (0 <= view_index < len(views)):
            raise GltfError(f"accessor {self.index}: bufferView {view_index} does not exist")
        view = views[view_index]
        data = self.doc.buffer_bytes(int(view.get("buffer", 0)))
        view_offset = int(view.get("byteOffset", 0))
        view_length = int(view.get("byteLength", 0))
        if view_offset < 0 or view_length < 0 or view_offset + view_length > len(data):
            raise GltfError(f"accessor {self.index}: bufferView {view_index} lies outside its buffer")
        if self.byte_offset < 0 or self.count < 0:
            raise GltfError(f"accessor {self.index}: negative byteOffset or count")
        matrix_order = int(self.type[-1]) if self.type.startswith("MAT") else 0
        # glTF matrix columns are aligned to four-byte boundaries for 1- and
        # 2-byte components.  values() exposes row-major numbers to callers.
        column_stride = ((size * matrix_order + 3) // 4 * 4) if matrix_order else 0
        element_size = column_stride * matrix_order if matrix_order else size * self.components
        # The final matrix column has no following column to align, so glTF
        # permits its trailing padding to be absent at the end of the accessor.
        element_span = ((matrix_order - 1) * column_stride + matrix_order * size
                        if matrix_order else element_size)
        start = view_offset + self.byte_offset
        stride = int(view.get("byteStride", 0)) or element_size
        if stride < element_size:
            raise GltfError(
                f"accessor {self.index}: byteStride {stride} is smaller than element size {element_size}")
        required_in_view = self.byte_offset + (max(0, self.count - 1) * stride + element_span
                                               if self.count else 0)
        if required_in_view > view_length:
            raise GltfError(
                f"accessor {self.index}: needs {required_in_view} bytes in bufferView {view_index}, "
                f"which holds {view_length}")
        if matrix_order:
            raw = [0] * (self.count * self.components)
            unpack = struct.Struct("<" + code).unpack_from
            for i in range(self.count):
                for column in range(matrix_order):
                    for row in range(matrix_order):
                        offset = start + i * stride + column * column_stride + row * size
                        raw[i * self.components + row * matrix_order + column] = unpack(data, offset)[0]
        elif stride == element_size and sys.byteorder == "little":
            flat = array(code)
            flat.frombytes(bytes(data[start:start + element_size * self.count]))
            raw = flat.tolist()
        else:
            raw = []
            unpack = struct.Struct("<" + code).unpack_from
            get = struct.Struct("<" + code * self.components).unpack_from
            if self.components == 1:
                for i in range(self.count):
                    raw.append(unpack(data, start + i * stride)[0])
            else:
                for i in range(self.count):
                    raw.extend(get(data, start + i * stride))
        return self._apply_sparse(raw)

    def _apply_sparse(self, raw: list) -> list:
        sparse = self.spec.get("sparse")
        if not sparse:
            return raw
        n = int(sparse.get("count", 0))
        if n < 0 or n > self.count:
            raise GltfError(f"accessor {self.index}: sparse count {n} is outside 0..{self.count}")
        idx_spec = sparse.get("indices") or {}
        val_spec = sparse.get("values") or {}
        views = self.doc.json.get("bufferViews") or []
        idx_view_index = int(idx_spec.get("bufferView", -1))
        val_view_index = int(val_spec.get("bufferView", -1))
        if not (0 <= idx_view_index < len(views)):
            raise GltfError(f"accessor {self.index}: sparse indices bufferView is missing")
        if not (0 <= val_view_index < len(views)):
            raise GltfError(f"accessor {self.index}: sparse values bufferView is missing")
        idx_comp = COMPONENT_TYPES.get(int(idx_spec.get("componentType", 0)))
        if idx_comp is None or idx_comp[0] not in ("B", "H", "I"):
            raise GltfError(f"accessor {self.index}: sparse indices must be unsigned integers")
        code, size, _ = idx_comp
        vcode, vsize, _ = COMPONENT_TYPES[self.component_type]
        matrix_order = int(self.type[-1]) if self.type.startswith("MAT") else 0
        column_stride = ((vsize * matrix_order + 3) // 4 * 4) if matrix_order else 0
        value_stride = column_stride * matrix_order if matrix_order else vsize * self.components
        value_span = ((matrix_order - 1) * column_stride + matrix_order * vsize
                        if matrix_order else value_stride)

        def view_bytes(view_index: int, relative_offset: int, required: int, label: str):
            view = views[view_index]
            data = self.doc.buffer_bytes(int(view.get("buffer", 0)))
            view_offset = int(view.get("byteOffset", 0))
            view_length = int(view.get("byteLength", 0))
            if view_offset < 0 or view_length < 0 or view_offset + view_length > len(data):
                raise GltfError(f"accessor {self.index}: sparse {label} bufferView lies outside its buffer")
            if relative_offset < 0 or relative_offset + required > view_length:
                raise GltfError(
                    f"accessor {self.index}: sparse {label} needs {required} bytes at relative offset "
                    f"{relative_offset}, bufferView holds {view_length}")
            return data, view_offset + relative_offset

        idx_data, idx_start = view_bytes(idx_view_index, int(idx_spec.get("byteOffset", 0)),
                                         n * size, "indices")
        val_data, val_start = view_bytes(
            val_view_index, int(val_spec.get("byteOffset", 0)),
            (n - 1) * value_stride + value_span if n else 0, "values")
        for i in range(n):
            target = struct.unpack_from("<" + code, idx_data, idx_start + i * size)[0]
            base = target * self.components
            if base + self.components > len(raw):
                raise GltfError(f"accessor {self.index}: sparse index {target} outside {self.count} elements")
            value_base = val_start + i * value_stride
            if matrix_order:
                for column in range(matrix_order):
                    for row in range(matrix_order):
                        raw[base + row * matrix_order + column] = struct.unpack_from(
                            "<" + vcode, val_data,
                            value_base + column * column_stride + row * vsize)[0]
            else:
                for c in range(self.components):
                    raw[base + c] = struct.unpack_from(
                        "<" + vcode, val_data, value_base + c * vsize)[0]
        return raw

    def values(self) -> list:
        if self._values is None:
            self._values = self._read_raw()
        return self._values

    def scalar(self, index: int):
        return self.values()[index]

    def vertex(self, index: int) -> tuple:
        """One element as a tuple; normalized integers are converted to their float value."""
        flat = self.values()
        base = index * self.components
        out = tuple(flat[base + c] for c in range(self.components))
        if self.normalized:
            out = tuple(normalize_component(v, self.component_type) for v in out)
        return out

    def min_max(self) -> tuple[tuple, tuple]:
        flat = self.values()
        if not flat:
            return ((), ())
        lows, highs = [], []
        for c in range(self.components):
            column = flat[c::self.components]
            lows.append(min(column))
            highs.append(max(column))
        return tuple(lows), tuple(highs)


class Gltf:
    """A parsed GLB: JSON tree, BIN chunk, buffers by index, accessors by index."""

    def __init__(self, json_data: dict, bin_chunk: bytes | None, source: Path | None = None,
                 chunks: list[tuple[int, bytes]] | None = None):
        self.json = json_data
        self.bin_chunk = bin_chunk
        self.source = source
        # Original chunk order, including extension chunks unknown to this reader.
        self.chunks = chunks or []
        self._buffers: dict[int, memoryview] = {}
        self._accessors: dict[int, Accessor] = {}

    # -- buffers ----------------------------------------------------------
    def buffer_bytes(self, index: int) -> memoryview:
        if index in self._buffers:
            return self._buffers[index]
        buffers = self.json.get("buffers") or []
        if not (0 <= index < len(buffers)):
            raise GltfError(f"buffer {index} does not exist")
        spec = buffers[index]
        uri = spec.get("uri")
        if uri is None:
            if index != 0 or self.bin_chunk is None:
                raise GltfError(f"buffer {index} has no uri and there is no BIN chunk")
            data = self.bin_chunk
        elif str(uri).startswith("data:"):
            try:
                payload = str(uri).split(",", 1)[1]
                data = base64.b64decode(payload)
            except Exception as exc:  # noqa: BLE001 - any malformed data URI is the same finding
                raise GltfError(f"buffer {index}: data URI does not decode: {exc}") from exc
        else:
            base = self.source.parent if self.source else Path(".")
            path = base / str(uri)
            if not path.exists():
                raise GltfError(f"buffer {index}: external file {path} does not exist")
            data = path.read_bytes()
        view = memoryview(data)
        self._buffers[index] = view
        return view

    # -- accessors --------------------------------------------------------
    def accessor(self, index: int) -> Accessor:
        if index not in self._accessors:
            specs = self.json.get("accessors") or []
            if not (0 <= index < len(specs)):
                raise GltfError(f"accessor {index} does not exist")
            self._accessors[index] = Accessor(self, index, specs[index])
        return self._accessors[index]

    def accessor_count(self) -> int:
        return len(self.json.get("accessors") or [])

    # -- writing ----------------------------------------------------------
    def append_accessor_data(self, accessor_index: int, values: list, component_type: int | None = None,
                             accessor_type: str | None = None) -> None:
        """Replace one accessor's data with `values`, appended to the BIN chunk.

        A new bufferView is created rather than overwriting the old bytes: a
        bufferView may be shared by several accessors, and rewriting in place
        would silently change the others.
        """
        spec = self.json["accessors"][accessor_index]
        ctype = int(component_type if component_type is not None else spec["componentType"])
        atype = accessor_type or spec["type"]
        code, size, _ = COMPONENT_TYPES[ctype]
        components = TYPE_COMPONENTS[atype]
        payload = struct.pack("<" + code * len(values), *values)
        buffers = self.json.setdefault("buffers", [])
        if not buffers or buffers[0].get("uri") is not None:
            raise GltfError("appending accessor data requires buffer 0 to use the GLB BIN chunk")
        while len(self.bin_chunk or b"") % 4:
            self.bin_chunk = (self.bin_chunk or b"") + b"\x00"
        offset = len(self.bin_chunk or b"")
        self.bin_chunk = (self.bin_chunk or b"") + payload
        buffers[0]["byteLength"] = len(self.bin_chunk)
        views = self.json.setdefault("bufferViews", [])
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(payload), "target": 34962})
        spec["bufferView"] = len(views) - 1
        spec["byteOffset"] = 0
        spec["componentType"] = ctype
        spec["type"] = atype
        spec["count"] = len(values) // components
        # The replacement buffer already contains every element.  Retaining a
        # sparse block would re-apply stale values from the old UV layout.
        spec.pop("sparse", None)
        if ctype == 5126:
            spec.pop("normalized", None)  # normalized is invalid for FLOAT accessors
            lows, highs = [], []
            for c in range(components):
                column = values[c::components]
                lows.append(min(column))
                highs.append(max(column))
            spec["min"] = lows
            spec["max"] = highs


def parse_bytes(data: bytes, source: Path | None = None) -> Gltf:
    if len(data) < 12:
        raise GltfError("shorter than the 12-byte GLB header")
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC:
        raise GltfError(f"not a GLB: magic is {magic!r}", 0)
    if version != GLB_VERSION:
        raise GltfError(f"GLB version {version}, this decoder reads version 2", 4)
    if length != len(data):
        raise GltfError(f"header says {length} bytes, file holds {len(data)}", 8)
    offset = 12
    json_data = None
    bin_chunk = None
    chunks: list[tuple[int, bytes]] = []
    while offset < len(data):
        if offset + 8 > len(data):
            raise GltfError(f"{len(data) - offset} trailing byte(s) cannot form a chunk header", offset)
        chunk_length, chunk_type = struct.unpack_from("<II", data, offset)
        if chunk_length % 4:
            raise GltfError(f"chunk at {offset} has non-four-byte-aligned length {chunk_length}", offset)
        start = offset + 8
        end = start + chunk_length
        if end > len(data):
            raise GltfError(f"chunk at {offset} claims {chunk_length} bytes past the end", offset)
        if offset == 12 and chunk_type != CHUNK_JSON:
            raise GltfError("the first GLB chunk must be JSON", offset)
        chunks.append((chunk_type, data[start:end]))
        if chunk_type == CHUNK_JSON:
            if json_data is not None:
                raise GltfError("more than one JSON chunk", offset)
            try:
                json_data = json.loads(data[start:end].decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise GltfError(f"JSON chunk is not UTF-8: {exc}", start) from exc
            except json.JSONDecodeError as exc:
                raise GltfError(f"JSON chunk does not parse: {exc}", start) from exc
            if not isinstance(json_data, dict):
                raise GltfError("the glTF JSON root must be an object", start)
        elif chunk_type == CHUNK_BIN:
            if bin_chunk is not None:
                raise GltfError("more than one BIN chunk", offset)
            bin_chunk = data[start:end]
        # Unknown chunk types are skipped: the spec requires readers to ignore them.
        offset = end
    if json_data is None:
        raise GltfError("no JSON chunk")
    return Gltf(json_data, bin_chunk, source, chunks)


def parse(path: str | Path) -> Gltf:
    path = Path(path)
    return parse_bytes(path.read_bytes(), path)


def encode_glb(doc: Gltf) -> bytes:
    """Encode current JSON/BIN while preserving unrelated chunks in their order."""
    json_bytes = json.dumps(doc.json, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    bin_bytes = doc.bin_chunk or b""
    bin_bytes += b"\x00" * ((4 - len(bin_bytes) % 4) % 4)
    if doc.chunks:
        chunks = []
        wrote_bin = False
        for chunk_type, payload in doc.chunks:
            if chunk_type == CHUNK_JSON:
                chunks.append((CHUNK_JSON, json_bytes))
            elif chunk_type == CHUNK_BIN:
                chunks.append((CHUNK_BIN, bin_bytes))
                wrote_bin = True
            else:
                chunks.append((chunk_type, payload))
        if bin_bytes and not wrote_bin:
            chunks.append((CHUNK_BIN, bin_bytes))
    else:
        chunks = [(CHUNK_JSON, json_bytes)]
        if bin_bytes:
            chunks.append((CHUNK_BIN, bin_bytes))
    total = 12 + sum(8 + len(payload) for _chunk_type, payload in chunks)
    out = bytearray(struct.pack("<4sII", GLB_MAGIC, GLB_VERSION, total))
    for chunk_type, payload in chunks:
        out += struct.pack("<II", len(payload), chunk_type) + payload
    return bytes(out)


def write_glb(path: str | Path, doc: Gltf) -> int:
    """Write the document as a GLB and return the number of bytes written."""
    payload = encode_glb(doc)
    Path(path).write_bytes(payload)
    return len(payload)


def make_glb(json_data: dict, bin_data: bytes = b"",
             chunks: list[tuple[int, bytes]] | None = None) -> bytes:
    """Build GLB bytes in memory — used by the fixture generator and the tests."""
    return encode_glb(Gltf(json_data, bin_data, chunks=chunks))
