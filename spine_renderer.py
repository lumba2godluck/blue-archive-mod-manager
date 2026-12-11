"""Built-in Spine 4.x renderer: assembles a character in its setup pose (no animation, no third-party viewer).

Reads the binary skeleton (.skel, Spine 4.2) and the .atlas (any number of pages), computes the bone transforms of the
setup pose, draws regions and meshes (weighted meshes included) with Pillow/numpy, and returns a PIL image.
Only needs Pillow and numpy.
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw


class SpineError(Exception):
    pass


# ======================================================================= atlas
@dataclass
class AtlasRegion:
    name: str
    page: str
    x: int
    y: int
    w: int          # packed size (unrotated)
    h: int
    ow: int         # original size
    oh: int
    ox: int         # offset (from the bottom-left of the original)
    oy: int
    rotate: int     # degrees: 0 or 90 (180/270 are rare)


@dataclass
class AtlasPage:
    name: str
    width: int = 0
    height: int = 0
    pma: bool = False


def parse_atlas(text: str) -> Tuple[List[AtlasPage], Dict[str, AtlasRegion]]:
    """Reads both atlas flavours: 'xy/size/orig/offset' and 'bounds/offsets', indented or not, with or without a space
    after the colon. A line without ':' is a name (a page after a blank line, otherwise a region); lines with ':' are properties."""
    pages: List[AtlasPage] = []
    regions: Dict[str, AtlasRegion] = {}
    page: Optional[AtlasPage] = None
    name: Optional[str] = None            # region being read
    props: Dict[str, List[str]] = {}

    def flush() -> None:
        nonlocal name, props
        if name is not None and page is not None:
            x = y = w = h = ox = oy = 0
            ow = oh = None
            if "bounds" in props:
                x, y, w, h = (int(float(t)) for t in props["bounds"][:4])
            if "xy" in props:
                x, y = int(float(props["xy"][0])), int(float(props["xy"][1]))
            if "size" in props:
                w, h = int(float(props["size"][0])), int(float(props["size"][1]))
            if "offsets" in props:
                ox, oy, ow, oh = (int(float(t)) for t in props["offsets"][:4])
            if "orig" in props:
                ow, oh = int(float(props["orig"][0])), int(float(props["orig"][1]))
            if "offset" in props:
                ox, oy = int(float(props["offset"][0])), int(float(props["offset"][1]))
            rot = props.get("rotate", ["false"])[0].lower()
            degrees = 90 if rot == "true" else (0 if rot == "false" else int(float(rot)))
            reg = AtlasRegion(name, page.name, x, y, w, h, ow if ow is not None else w, oh if oh is not None else h,
                              ox, oy, degrees)
            idx = props.get("index", ["-1"])[0]
            regions.setdefault(name if idx in ("-1", "") else f"{name}{idx}", reg)
            regions.setdefault(name, reg)
        name, props = None, {}

    new_page = True
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            flush()
            new_page = True
            continue
        if ":" not in line:
            flush()
            if new_page or page is None:
                page = AtlasPage(line)
                pages.append(page)
                new_page = False
            else:
                name = line
            continue
        key, _, val = line.partition(":")
        key, vals = key.strip(), [v.strip() for v in val.split(",")]
        if name is None and page is not None:       # page header
            if key == "size":
                page.width, page.height = int(float(vals[0])), int(float(vals[1]))
            elif key == "pma":
                page.pma = vals[0].lower() == "true"
        else:
            props[key] = vals
    flush()
    return pages, regions


# ===================================================================== skeleton
class _Reader:
    def __init__(self, data: bytes):
        self.b, self.p = data, 0

    def byte(self) -> int:
        v = self.b[self.p]
        self.p += 1
        return v

    def sbyte(self) -> int:
        v = self.byte()
        return v - 256 if v > 127 else v

    def boolean(self) -> bool:
        return self.byte() != 0

    def f(self) -> float:
        v = struct.unpack_from(">f", self.b, self.p)[0]
        self.p += 4
        return v

    def i32(self) -> int:
        v = struct.unpack_from(">i", self.b, self.p)[0]
        self.p += 4
        return v

    def s16(self) -> int:
        v = struct.unpack_from(">h", self.b, self.p)[0]
        self.p += 2
        return v

    def var(self) -> int:
        r = sh = 0
        while True:
            c = self.byte()
            r |= (c & 0x7F) << sh
            if not c & 0x80:
                return r
            sh += 7

    def string(self) -> Optional[str]:
        n = self.var()
        if n == 0:
            return None
        if n == 1:
            return ""
        v = self.b[self.p:self.p + n - 1].decode("utf-8", "replace")
        self.p += n - 1
        return v

    def floats(self, n: int) -> List[float]:
        v = list(struct.unpack_from(f">{n}f", self.b, self.p)) if n else []
        self.p += 4 * n
        return v


@dataclass
class Bone:
    name: str
    parent: int
    rotation: float
    x: float
    y: float
    sx: float
    sy: float
    shx: float
    shy: float
    length: float
    mode: int
    # world matrix [a b c d] and position
    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 1.0
    wx: float = 0.0
    wy: float = 0.0


@dataclass
class Slot:
    name: str
    bone: int
    color: Tuple[float, float, float, float]
    attachment: Optional[str]
    blend: int  # 0 normal, 1 additive, 2 multiply, 3 screen


@dataclass
class Attachment:
    kind: str                       # region / mesh / clipping / other
    name: str
    path: str = ""
    color: Tuple[float, float, float, float] = (1, 1, 1, 1)
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    sx: float = 1.0
    sy: float = 1.0
    width: float = 0.0
    height: float = 0.0
    uvs: List[float] = field(default_factory=list)
    triangles: List[int] = field(default_factory=list)
    vertices: List[float] = field(default_factory=list)   # unweighted: x,y pairs
    bones: Optional[List[int]] = None                      # weighted: [n, b0.., n, b0..]
    weights: Optional[List[float]] = None                  # weighted: vx, vy, w per influence
    end_slot: int = -1
    sequence: Optional[Tuple[int, int, int, int]] = None   # count, start, digits, setupIndex
    # linked mesh
    parent_skin: Optional[str] = None
    parent_name: Optional[str] = None


@dataclass
class Skeleton:
    version: str
    bones: List[Bone]
    slots: List[Slot]
    skins: Dict[str, Dict[int, Dict[str, Attachment]]]
    bounds: Tuple[float, float, float, float]


def _color(v: int) -> Tuple[float, float, float, float]:
    v &= 0xFFFFFFFF
    return ((v >> 24) / 255.0, ((v >> 16) & 255) / 255.0, ((v >> 8) & 255) / 255.0, (v & 255) / 255.0)


def parse_skel(data: bytes) -> Skeleton:
    try:
        return _parse_skel(data)
    except (IndexError, struct.error, UnicodeDecodeError, ValueError) as exc:
        raise SpineError(f"Could not read the skeleton file ({exc}). Is it a Spine 4.2 .skel?")


def _parse_skel(data: bytes) -> Skeleton:
    r = _Reader(data)
    r.i32(); r.i32()
    version = r.string() or ""
    if not version.startswith("4."):
        raise SpineError(f"Spine version {version or '?'} is not supported (only 4.x).")
    x, y, w, h = r.f(), r.f(), r.f(), r.f()
    r.f()  # reference scale
    nonessential = r.boolean()
    if nonessential:
        r.f(); r.string(); r.string()
    strings = [r.string() or "" for _ in range(r.var())]

    def sref() -> Optional[str]:
        i = r.var()
        return strings[i - 1] if i else None

    bones: List[Bone] = []
    for i in range(r.var()):
        name = r.string() or f"bone{i}"
        parent = r.var() if i else -1
        v = r.floats(8)
        mode = r.var()
        r.boolean()  # skin required
        if nonessential:
            r.i32(); r.string(); r.boolean()
        bones.append(Bone(name, parent, *v, mode))

    slots: List[Slot] = []
    for i in range(r.var()):
        name = r.string() or f"slot{i}"
        bone = r.var()
        col = _color(r.i32())
        r.i32()  # dark color
        att = sref()
        blend = r.var()
        if nonessential:
            r.boolean()
        slots.append(Slot(name, bone, col, att, blend))

    # constraints are not applied (setup pose only), but they have to be read to reach the skins
    for _ in range(r.var()):  # IK
        r.string(); r.var()
        for _ in range(r.var()):
            r.var()
        r.var()
        fl = r.byte()
        if fl & 32 and fl & 64:
            r.f()
        if fl & 128:
            r.f()
    for _ in range(r.var()):  # transform
        r.string(); r.var()
        for _ in range(r.var()):
            r.var()
        r.var()
        fl = r.byte()
        for bit in (8, 16, 32, 64, 128):
            if fl & bit:
                r.f()
        fl = r.byte()
        for bit in (1, 2, 4, 8, 16, 32, 64):
            if fl & bit:
                r.f()
    for _ in range(r.var()):  # path
        r.string(); r.var()
        for _ in range(r.var()):
            r.var()
        r.var()
        fl = r.byte()
        if fl & 128:
            r.f()
        for _ in range(5):
            r.f()
    for _ in range(r.var()):  # physics
        r.string(); r.var(); r.var()
        fl = r.byte()
        for bit in (2, 4, 8, 16, 32):
            if fl & bit:
                r.f()
        if fl & 64:
            r.f()
        r.byte()
        for _ in range(3):
            r.f()
        if fl & 128:
            r.f()
        r.f(); r.f()
        fl2 = r.byte()
        if fl2 & 128:
            r.f()

    def vertices(att: Attachment, count: int, weighted: Optional[bool] = None) -> None:
        if weighted is None:
            weighted = r.boolean()
        if not weighted:
            att.vertices = r.floats(count * 2)
            return
        bl: List[int] = []
        wl: List[float] = []
        for _ in range(count):
            nb = r.var()
            bl.append(nb)
            for _ in range(nb):
                bl.append(r.var())
                wl.extend(r.floats(3))
        att.bones, att.weights = bl, wl

    def attachment(slot_name: str, default_name: str) -> Optional[Attachment]:
        flags = r.byte()
        name = sref() if flags & 8 else default_name
        kind = flags & 7
        if kind == 0:  # region
            a = Attachment("region", name or "")
            a.path = (sref() if flags & 16 else None) or name or ""
            a.color = _color(r.i32()) if flags & 32 else (1, 1, 1, 1)
            if flags & 64:
                a.sequence = (r.var(), r.var(), r.var(), r.var())
            a.rotation = r.f() if flags & 128 else 0.0
            a.x, a.y, a.sx, a.sy, a.width, a.height = r.floats(6)
            return a
        if kind == 1:  # bounding box
            vertices(Attachment("other", name or ""), r.var())
            if nonessential:
                r.i32()
            return None
        if kind in (2, 3):  # mesh / linked mesh
            a = Attachment("mesh", name or "")
            a.path = (sref() if flags & 16 else None) or name or ""
            a.color = _color(r.i32()) if flags & 32 else (1, 1, 1, 1)
            if flags & 64:
                a.sequence = (r.var(), r.var(), r.var(), r.var())
            if kind == 2:
                hull = r.var()
                count = r.var()
                vertices(a, count, bool(flags & 128))
                a.uvs = r.floats(count * 2)
                a.triangles = [r.var() for _ in range(max(2 * count - hull - 2, 0) * 3)]
                if nonessential:
                    for _ in range(r.var()):
                        r.var()
                    r.f(); r.f()
            else:
                a.parent_skin = sref()
                a.parent_name = sref()
                if nonessential:
                    r.f(); r.f()
                a.kind = "linkedmesh"
            return a
        if kind == 4:  # path
            count = r.var()
            vertices(Attachment("other", ""), count)
            r.floats(count // 3)
            if nonessential:
                r.i32()
            return None
        if kind == 5:  # point
            r.f(); r.f(); r.f()
            if nonessential:
                r.i32()
            return None
        if kind == 6:  # clipping
            a = Attachment("clipping", name or "")
            a.end_slot = r.var()
            vertices(a, r.var())
            if nonessential:
                r.i32()
            return a
        raise SpineError(f"Unknown attachment type {kind}")

    def skin(default: bool):
        if default:
            count = r.var()
            if count == 0:
                return "default", {}
            name = "default"
        else:
            name = sref() or "skin"
            for _ in range(r.var()):
                r.var()
            for _ in range(4):  # ik / transform / path / physics constraints of the skin
                for _ in range(r.var()):
                    r.var()
            count = r.var()
        table: Dict[int, Dict[str, Attachment]] = {}
        for _ in range(count):
            slot_index = r.var()
            for _ in range(r.var()):
                aname = sref() or ""
                a = attachment(slots[slot_index].name if slot_index < len(slots) else "", aname)
                if a is not None:
                    table.setdefault(slot_index, {})[aname] = a
        return name, table

    skins: Dict[str, Dict[int, Dict[str, Attachment]]] = {}
    nm, tb = skin(True)
    skins[nm] = tb
    for _ in range(r.var()):
        nm, tb = skin(False)
        skins[nm] = tb
    # linked meshes take the geometry of their parent mesh
    for table in skins.values():
        for slot_index, atts in table.items():
            for a in atts.values():
                if a.kind != "linkedmesh":
                    continue
                parent = skins.get(a.parent_skin or "default", {}).get(slot_index, {}).get(a.parent_name or "")
                if parent is not None:
                    a.uvs, a.triangles, a.vertices = parent.uvs, parent.triangles, parent.vertices
                    a.bones, a.weights = parent.bones, parent.weights
                    a.kind = "mesh"
    return Skeleton(version, bones, slots, skins, (x, y, w, h))


# ================================================================== world pose
def compute_world(bones: List[Bone]) -> None:
    """Setup-pose world transforms (Spine 4.x rules for the five inherit modes). Parents come before children."""
    deg = math.pi / 180.0
    for i, bn in enumerate(bones):
        rx = (bn.rotation + bn.shx) * deg
        ry = (bn.rotation + 90.0 + bn.shy) * deg
        la, lb = math.cos(rx) * bn.sx, math.cos(ry) * bn.sy
        lc, ld = math.sin(rx) * bn.sx, math.sin(ry) * bn.sy
        if bn.parent < 0:
            bn.a, bn.b, bn.c, bn.d, bn.wx, bn.wy = la, lb, lc, ld, bn.x, bn.y
            continue
        p = bones[bn.parent]
        pa, pb, pc, pd = p.a, p.b, p.c, p.d
        bn.wx = pa * bn.x + pb * bn.y + p.wx
        bn.wy = pc * bn.x + pd * bn.y + p.wy
        mode = bn.mode
        if mode == 0:  # normal
            bn.a, bn.b = pa * la + pb * lc, pa * lb + pb * ld
            bn.c, bn.d = pc * la + pd * lc, pc * lb + pd * ld
        elif mode == 1:  # only translation
            bn.a, bn.b, bn.c, bn.d = la, lb, lc, ld
        elif mode == 2:  # no rotation or reflection
            s = pa * pa + pc * pc
            if s > 0.0001:
                s = abs(pa * pd - pb * pc) / s
                pb, pd = pc * s, pa * s
                prx = math.degrees(math.atan2(pc, pa))
            else:
                pa = pc = 0.0
                prx = 90.0 - math.degrees(math.atan2(pd, pb))
            rx = (bn.rotation + bn.shx - prx) * deg
            ry = (bn.rotation + bn.shy - prx + 90.0) * deg
            la, lb = math.cos(rx) * bn.sx, math.cos(ry) * bn.sy
            lc, ld = math.sin(rx) * bn.sx, math.sin(ry) * bn.sy
            bn.a, bn.b = pa * la + pb * lc, pa * lb + pb * ld
            bn.c, bn.d = pc * la + pd * lc, pc * lb + pd * ld
        else:  # 3 = no scale, 4 = no scale or reflection
            rot = bn.rotation * deg
            cs, sn = math.cos(rot), math.sin(rot)
            za, zc = pa * cs + pb * sn, pc * cs + pd * sn
            s = math.hypot(za, zc)
            if s > 0.00001:
                s = 1.0 / s
            za, zc = za * s, zc * s
            s = math.hypot(za, zc)
            if mode == 3 and (pa * pd - pb * pc < 0) != ((bn.sx < 0) != (bn.sy < 0)):
                s = -s
            rot = math.pi / 2 + math.atan2(zc, za)
            zb, zd = math.cos(rot) * s, math.sin(rot) * s
            shx, shy = bn.shx * deg, (90.0 + bn.shy) * deg
            la, lb = math.cos(shx) * bn.sx, math.cos(shy) * bn.sy
            lc, ld = math.sin(shx) * bn.sx, math.sin(shy) * bn.sy
            bn.a, bn.b = za * la + zb * lc, za * lb + zb * ld
            bn.c, bn.d = zc * la + zd * lc, zc * lb + zd * ld


def character_slots(skel: Skeleton) -> set:
    """Slots that belong to the character. Blue Archive style rigs keep the character under a bone named 'PC' and the
    scenery under 'BG'; without a 'PC' bone, everything that is not under a 'BG*' bone counts as the character."""
    bones = skel.bones

    def under(idx: int, test) -> bool:
        while idx >= 0:
            if test(bones[idx].name):
                return True
            idx = bones[idx].parent
        return False

    if any(b.name.lower() == "pc" for b in bones):
        keep = {i for i, s in enumerate(skel.slots) if under(s.bone, lambda n: n.lower() == "pc")}
    else:
        keep = {i for i, s in enumerate(skel.slots) if not under(s.bone, lambda n: n.lower().startswith("bg"))}
    return keep or set(range(len(skel.slots)))


# ===================================================================== sprites
class _Sprites:
    """Cuts regions out of the atlas pages: un-rotates them and keeps them as premultiplied uint8 with a transparent border."""

    def __init__(self, pages: List[AtlasPage], images: Dict[str, Image.Image], regions: Dict[str, AtlasRegion]):
        self.pages = {p.name: p for p in pages}
        self.images = images
        self.regions = regions
        self.cache: Dict[str, Optional[np.ndarray]] = {}

    def get(self, name: str):
        reg = self.regions.get(name)
        if reg is None:
            return None, None
        if name not in self.cache:
            self.cache[name] = self._cut(reg)
        return reg, self.cache[name]

    def _cut(self, reg: AtlasRegion) -> Optional[np.ndarray]:
        img = self.images.get(reg.page)
        if img is None:
            return None
        if reg.rotate in (90, 270):
            box = (reg.x, reg.y, reg.x + reg.h, reg.y + reg.w)
        else:
            box = (reg.x, reg.y, reg.x + reg.w, reg.y + reg.h)
        crop = img.crop(box)
        if reg.rotate == 90:
            crop = crop.transpose(Image.Transpose.ROTATE_270)   # stored turned 90° counter-clockwise
        elif reg.rotate == 180:
            crop = crop.transpose(Image.Transpose.ROTATE_180)
        elif reg.rotate == 270:
            crop = crop.transpose(Image.Transpose.ROTATE_90)
        arr = np.asarray(crop.convert("RGBA"), dtype=np.uint8)
        if not self.pages[reg.page].pma:
            rgb = arr[..., :3].astype(np.uint16) * arr[..., 3:4].astype(np.uint16)
            arr = np.concatenate([((rgb + 127) // 255).astype(np.uint8), arr[..., 3:4]], axis=2)
        return np.pad(arr, ((1, 1), (1, 1), (0, 0)))


# ===================================================================== drawing
@dataclass
class _Item:
    verts: np.ndarray          # (n, 2) world
    uvs: np.ndarray            # (n, 2) in pixels of the original (unpacked) image
    tris: np.ndarray           # (m, 3)
    sprite: np.ndarray
    px0: int
    py0: int
    tint: Tuple[float, float, float, float]
    blend: int
    slot: int


def _mesh_world(att: Attachment, bones: List[Bone], bone_idx: int) -> np.ndarray:
    if att.bones is None:
        v = np.asarray(att.vertices, dtype=np.float64).reshape(-1, 2)
        b = bones[bone_idx]
        return np.stack([b.a * v[:, 0] + b.b * v[:, 1] + b.wx, b.c * v[:, 0] + b.d * v[:, 1] + b.wy], axis=1)
    cnt = len(att.bones)
    vid, bid = [], []
    i = vert = 0
    bl = att.bones
    while i < cnt:
        n = bl[i]
        for k in range(n):
            vid.append(vert)
            bid.append(bl[i + 1 + k])
        i += n + 1
        vert += 1
    vid_a = np.asarray(vid)
    bid_a = np.asarray(bid)
    wgt = np.asarray(att.weights, dtype=np.float64).reshape(-1, 3)
    m = np.array([[b.a, b.b, b.c, b.d, b.wx, b.wy] for b in bones])[bid_a]
    x = m[:, 0] * wgt[:, 0] + m[:, 1] * wgt[:, 1] + m[:, 4]
    y = m[:, 2] * wgt[:, 0] + m[:, 3] * wgt[:, 1] + m[:, 5]
    return np.stack([np.bincount(vid_a, wgt[:, 2] * x, vert), np.bincount(vid_a, wgt[:, 2] * y, vert)], axis=1)


def _sample(sprite: np.ndarray, px0: int, py0: int, U: np.ndarray, V: np.ndarray) -> np.ndarray:
    """Bilinear sample (premultiplied) at original-image pixel coordinates; outside the packed area it is transparent."""
    hp, wp = sprite.shape[:2]
    cx = np.clip(U - px0 - 0.5 + 1.0, 0.0, wp - 1.0001)
    cy = np.clip(V - py0 - 0.5 + 1.0, 0.0, hp - 1.0001)
    x0, y0 = cx.astype(np.int32), cy.astype(np.int32)
    fx, fy = (cx - x0)[:, None].astype(np.float32), (cy - y0)[:, None].astype(np.float32)
    s = sprite
    top = s[y0, x0].astype(np.float32) * (1 - fx) + s[y0, x0 + 1].astype(np.float32) * fx
    bot = s[y0 + 1, x0].astype(np.float32) * (1 - fx) + s[y0 + 1, x0 + 1].astype(np.float32) * fx
    return (top * (1 - fy) + bot * fy) * (1.0 / 255.0)


def _blend(dst: np.ndarray, src: np.ndarray, mode: int) -> np.ndarray:
    sa = src[:, 3:4]
    if mode == 1:      # additive
        return np.concatenate([dst[:, :3] + src[:, :3], dst[:, 3:4]], axis=1)
    if mode == 2:      # multiply
        return np.concatenate([src[:, :3] * dst[:, :3] + dst[:, :3] * (1 - sa), dst[:, 3:4]], axis=1)
    if mode == 3:      # screen
        return np.concatenate([src[:, :3] + dst[:, :3] * (1 - src[:, :3]), src[:, 3:4] + dst[:, 3:4] * (1 - sa)], axis=1)
    return src + dst * (1 - sa)


def _draw(canvas: np.ndarray, it: _Item, pts: np.ndarray, clip: Optional[np.ndarray]) -> None:
    h, w = canvas.shape[:2]
    tr, tg, tb, ta = it.tint
    mult = np.array([tr * ta, tg * ta, tb * ta, ta], dtype=np.float32)
    for t in it.tris:
        p = pts[t]
        x0 = max(int(math.floor(p[:, 0].min())), 0)
        x1 = min(int(math.ceil(p[:, 0].max())), w - 1)
        y0 = max(int(math.floor(p[:, 1].min())), 0)
        y1 = min(int(math.ceil(p[:, 1].max())), h - 1)
        if x1 < x0 or y1 < y0:
            continue
        (ax, ay), (bx, by), (cx, cy) = p
        det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(det) < 1e-9:
            continue
        X, Y = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        l0 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / det
        l1 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / det
        l2 = 1.0 - l0 - l1
        inside = (l0 >= -1e-6) & (l1 >= -1e-6) & (l2 >= -1e-6)
        if not inside.any():
            continue
        l0, l1, l2 = l0[inside], l1[inside], l2[inside]
        uv = it.uvs[t]
        U = l0 * uv[0, 0] + l1 * uv[1, 0] + l2 * uv[2, 0]
        V = l0 * uv[0, 1] + l1 * uv[1, 1] + l2 * uv[2, 1]
        src = _sample(it.sprite, it.px0, it.py0, U, V) * mult
        if clip is not None:
            src = src * clip[y0:y1 + 1, x0:x1 + 1][inside][:, None]
        region = canvas[y0:y1 + 1, x0:x1 + 1]
        region[inside] = _blend(region[inside], src, it.blend)


def render_skeleton(skel: Skeleton, atlas_text: str, page_images: Dict[str, Image.Image],
                    only_character: bool = True, max_size: int = 1400, supersample: int = 2,
                    background: Tuple[int, int, int] = (150, 170, 194)) -> Image.Image:
    """Setup-pose image of the skeleton, as an opaque RGB picture on `background`."""
    pages, regions = parse_atlas(atlas_text)
    sprites = _Sprites(pages, page_images, regions)
    compute_world(skel.bones)
    keep = character_slots(skel) if only_character else set(range(len(skel.slots)))
    table = skel.skins.get("default") or next(iter(skel.skins.values()), {})

    items: List[Optional[_Item]] = []
    clips: List[Tuple[int, int, np.ndarray]] = []     # (first slot, last slot, polygon)
    missing = set()
    for si, slot in enumerate(skel.slots):
        if si not in keep or not slot.attachment:
            continue
        att = table.get(si, {}).get(slot.attachment)
        if att is None:
            continue
        if att.kind == "clipping":
            clips.append((si + 1, att.end_slot, _mesh_world(att, skel.bones, slot.bone)))
            continue
        tint = tuple(slot.color[k] * att.color[k] for k in range(4))
        if tint[3] <= 0.003:
            continue
        path = att.path
        if att.sequence:
            _, start, digits, setup = att.sequence
            path = f"{path}{str(start + setup).zfill(digits)}"
        reg, sprite = sprites.get(path)
        if reg is None or sprite is None:
            missing.add(path)
            continue
        px0, py0 = reg.ox, reg.oh - reg.oy - reg.h
        if att.kind == "region":
            hw, hh = att.width / 2.0 * att.sx, att.height / 2.0 * att.sy
            rot = math.radians(att.rotation)
            cs, sn = math.cos(rot), math.sin(rot)
            corners = np.array([(-hw, hh), (hw, hh), (hw, -hh), (-hw, -hh)], dtype=np.float64)
            lx = corners[:, 0] * cs - corners[:, 1] * sn + att.x
            ly = corners[:, 0] * sn + corners[:, 1] * cs + att.y
            b = skel.bones[slot.bone]
            verts = np.stack([b.a * lx + b.b * ly + b.wx, b.c * lx + b.d * ly + b.wy], axis=1)
            uvs = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=np.float64) * (reg.ow, reg.oh)
            tris = np.array([(0, 1, 2), (2, 3, 0)])
        else:
            if not att.triangles:
                continue
            verts = _mesh_world(att, skel.bones, slot.bone)
            uvs = np.asarray(att.uvs, dtype=np.float64).reshape(-1, 2) * (reg.ow, reg.oh)
            tris = np.asarray(att.triangles, dtype=np.int64).reshape(-1, 3)
        items.append(_Item(verts, uvs, tris, sprite, px0, py0, tint, slot.blend, si))
    if not items:
        raise SpineError("Nothing to draw: no visible attachments in the setup pose.")

    allv = np.concatenate([it.verts for it in items])
    minx, miny = allv.min(axis=0)
    maxx, maxy = allv.max(axis=0)
    span = max(maxx - minx, maxy - miny, 1.0)
    scale = (max_size * supersample) / span
    pad = 8
    width = int((maxx - minx) * scale) + 2 * pad
    height = int((maxy - miny) * scale) + 2 * pad
    canvas = np.empty((height, width, 4), dtype=np.float32)
    canvas[...] = (background[0] / 255.0, background[1] / 255.0, background[2] / 255.0, 1.0)

    def to_px(v: np.ndarray) -> np.ndarray:
        return np.stack([(v[:, 0] - minx) * scale + pad, (maxy - v[:, 1]) * scale + pad], axis=1)

    clip_masks: Dict[int, np.ndarray] = {}
    for first, last, poly in clips:
        m = Image.new("L", (width, height), 0)
        ImageDraw.Draw(m).polygon([tuple(q) for q in to_px(poly)], fill=255)
        clip_masks[id(poly)] = np.asarray(m, dtype=np.float32) / 255.0
    for it in items:
        mask = None
        for first, last, poly in clips:
            if first <= it.slot <= last:
                mask = clip_masks[id(poly)]
        _draw(canvas, it, to_px(it.verts), mask)

    rgb = (np.clip(canvas[..., :3], 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    out = Image.fromarray(rgb, "RGB")
    # crop to what was drawn (the vertex bounds can include large soft glows)
    diff = np.abs(rgb.astype(np.int16) - np.array(background, dtype=np.int16)).max(axis=2) > 6
    if diff.any():
        ys, xs = np.where(diff)
        m = 24 * supersample
        out = out.crop((max(xs.min() - m, 0), max(ys.min() - m, 0), min(xs.max() + m, width), min(ys.max() + m, height)))
    if supersample > 1:
        out = out.resize((max(out.width // supersample, 1), max(out.height // supersample, 1)), Image.Resampling.LANCZOS)
    return out


def render_folder(folder: Path, only_character: bool = True, **kw) -> Image.Image:
    """Render the skeleton found in a preview folder (.skel + .atlas + the atlas page PNGs)."""
    folder = Path(folder)
    skels = sorted(folder.glob("*.skel"))
    if not skels:
        if list(folder.glob("*.json")):
            raise SpineError("Only binary Spine skeletons (.skel) are supported, not .json.")
        raise SpineError("No .skel file found in the preview folder.")
    skel_path = skels[0]
    for p in skels:  # prefer the skeleton that has an atlas of the same name
        if p.with_suffix(".atlas").exists():
            skel_path = p
            break
    atlas_path = skel_path.with_suffix(".atlas")
    if not atlas_path.exists():
        others = sorted(folder.glob("*.atlas"))
        if not others:
            raise SpineError("No .atlas file found in the preview folder.")
        atlas_path = others[0]
    atlas_text = atlas_path.read_text(encoding="utf-8", errors="replace")
    pages, _ = parse_atlas(atlas_text)
    files = {p.name.lower(): p for p in folder.glob("*.png")}
    images: Dict[str, Image.Image] = {}
    for pg in pages:
        f = files.get(pg.name.lower()) or files.get(Path(pg.name).stem.lower() + ".png")
        if f is None:
            raise SpineError(f"Atlas page {pg.name} is missing (extracted: {', '.join(sorted(files)) or 'no PNG'}).")
        images[pg.name] = Image.open(f).convert("RGBA")
    skel = parse_skel(skel_path.read_bytes())
    return render_skeleton(skel, atlas_text, images, only_character=only_character, **kw)
