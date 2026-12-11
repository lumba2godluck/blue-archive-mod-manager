"""Compare an original game bundle with a mod bundle: which assets are missing, extra or changed.

Usage:   python compare_bundles.py ORIGINAL.bundle MOD.bundle [ORIGINAL2.bundle MOD2.bundle ...]
Example: python compare_bundles.py "backups\\GameData\\Windows\\assets-_mx-spinelobbies-yuuka_home-_mxdependency-2024-11-18_002_assets_all_459169666.bundle" "mods\\Yuuka\\assets-_mx-spinelobbies-yuuka_home-_mxdependency-2024-11-18_002_assets_all_793614109.bundle"
The report is printed and saved to bundle_compare.txt. Needs: pip install UnityPy
"""
import hashlib
import sys
from collections import Counter
from pathlib import Path

import UnityPy


def describe(path: str) -> dict:
    raw = Path(path).read_bytes()          # read into memory: no file handle stays open
    env = UnityPy.load(raw)
    info = {"path": path, "size": len(raw), "unity": "?", "types": Counter(), "objs": {}, "container": set(), "errors": 0}
    for obj in env.objects:
        kind = obj.type.name
        info["types"][kind] += 1
        try:
            info["unity"] = str(getattr(obj.assets_file, "unity_version", info["unity"]))
        except Exception:
            pass
        name, sig = None, ""
        try:
            data = obj.read()
            name = getattr(data, "m_Name", None) or getattr(data, "name", None)
            if kind == "TextAsset":
                script = data.m_Script
                body = script.encode("utf-8", "surrogateescape") if isinstance(script, str) else bytes(script)
                sig = f"{len(body)} bytes, sha1 {hashlib.sha1(body).hexdigest()[:10]}"
            elif kind == "Texture2D":
                sig = f"{data.m_Width}x{data.m_Height}, format {data.m_TextureFormat}"
            elif kind == "AssetBundle":
                items = data.m_Container
                items = items.items() if hasattr(items, "items") else items
                for k, _ in items:
                    info["container"].add(str(k))
        except Exception as exc:
            info["errors"] += 1
            sig = f"(could not read: {type(exc).__name__})"
        info["objs"][(kind, name or f"path_id {obj.path_id}")] = sig
    return info


def report(orig: dict, mod: dict, out) -> None:
    def p(*a):
        line = " ".join(str(x) for x in a)
        print(line)
        out.append(line)

    p("=" * 78)
    for label, d in (("ORIGINAL", orig), ("MOD", mod)):
        p(f"{label}: {Path(d['path']).name}")
        p(f"   {d['size']} bytes, Unity {d['unity']}, {sum(d['types'].values())} objects: {dict(d['types'])}")
    ko, km = set(orig["objs"]), set(mod["objs"])
    for title, keys, src in (("Only in ORIGINAL (missing from the mod)", ko - km, orig),
                             ("Only in MOD (extra)", km - ko, mod)):
        p(f"\n{title}: {len(keys)}")
        for k in sorted(keys)[:60]:
            p(f"   {k[0]:12} {k[1]}   {src['objs'][k]}")
    changed = [k for k in sorted(ko & km) if orig["objs"][k] != mod["objs"][k]]
    p(f"\nSame name, different content: {len(changed)}")
    for k in changed[:60]:
        p(f"   {k[0]:12} {k[1]}\n        original: {orig['objs'][k]}\n        mod:      {mod['objs'][k]}")
    co, cm = orig["container"], mod["container"]
    p(f"\nAsset paths (AssetBundle container): original {len(co)}, mod {len(cm)}")
    for title, keys in (("only in original", co - cm), ("only in mod", cm - co)):
        p(f"   {title}: {len(keys)}")
        for k in sorted(keys)[:30]:
            p(f"      {k}")


def main(argv) -> int:
    if len(argv) < 3 or len(argv) % 2 == 0:
        print(__doc__)
        return 1
    out: list = []
    for i in range(1, len(argv), 2):
        try:
            report(describe(argv[i]), describe(argv[i + 1]), out)
        except Exception as exc:
            print(f"Could not compare {argv[i]} and {argv[i + 1]}: {exc}")
            out.append(f"Could not compare {argv[i]} and {argv[i + 1]}: {exc}")
    Path("bundle_compare.txt").write_text("\n".join(out), encoding="utf-8")
    print("\nSaved: bundle_compare.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
