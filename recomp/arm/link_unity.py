#!/usr/bin/env python3
"""Lift libunity.so and libmain.so above an existing libil2cpp image and link one guest image.

The il2cpp lift is reused. Unity and libmain are slid so their guest addresses do not overlap,
then gen/*.c, table.c and the flat image are rewritten for one link.
"""
import os, re, sys, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import elf_arm

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.dirname(os.path.abspath(__file__))


def entries(gen_dir):
    found = set()
    for name in os.listdir(gen_dir):
        if not (name.startswith("f") and name.endswith(".c")):
            continue
        text = open(os.path.join(gen_dir, name), encoding="utf-8", errors="replace").read()
        for m in re.findall(r"void F_([0-9A-F]+)\(void\)", text):
            found.add(int(m, 16))
    return found


def slide_for(prev_size):
    return (prev_size + 0xFFFF) & ~0xFFFF


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build/games/automatoys-v7a/unpacked/base/lib/armeabi-v7a")
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "build/lib-42f1ed0f1a77")
    il = elf_arm.load(os.path.join(base, "libil2cpp.so"))
    unity_path = os.path.join(base, "libunity.so")
    main_path = os.path.join(base, "libmain.so")
    su = slide_for(il.size)
    un = elf_arm.load(unity_path)
    elf_arm.apply_slide(un, su)
    sm = slide_for(un.size)
    mn = elf_arm.load(main_path)
    elf_arm.apply_slide(mn, sm)
    print(f"il2cpp 0x0..0x{il.size:X}  unity +0x{su:X} size 0x{un.size:X}  main +0x{sm:X} size 0x{mn.size:X}")

    def lift(path, slide, dest):
        os.makedirs(dest, exist_ok=True)
        cmd = [sys.executable, os.path.join(HERE, "build_arm.py"), path, dest, "--slide", hex(slide), "--no-table"]
        print("+", " ".join(cmd), flush=True)
        subprocess.run(cmd, check=True, cwd=ROOT)

    lift(unity_path, su, os.path.join(ROOT, "build/lib-unity"))
    lift(main_path, sm, os.path.join(ROOT, "build/lib-main"))

    os.makedirs(f"{out}/gen", exist_ok=True)
    for src_dir, base_i in ((os.path.join(ROOT, "build/lib-unity/gen"), 200),
                            (os.path.join(ROOT, "build/lib-main/gen"), 400)):
        for name in os.listdir(src_dir):
            if name.startswith("f") and name.endswith(".c"):
                n = int(name[1:-2])
                data = open(os.path.join(src_dir, name), encoding="utf-8", errors="replace").read()
                open(f"{out}/gen/f{base_i + n:03d}.c", "w").write(data)

    funcs = sorted(entries(f"{out}/gen"))
    print(f"combined functions {len(funcs)}")

    mem = bytearray(mn.size)
    for img in (il, un, mn):
        for va, data, _msz in img.segments:
            mem[va:va + len(data)] = data
    open(f"{out}/libil2cpp.img", "wb").write(mem)

    imports, seen = [], set()
    exported = {}
    for img in (il, un, mn):
        for n, v in img.exports.items():
            exported.setdefault(n, v)
    for img in (il, un, mn):
        for n in img.imports:
            if n in exported or n in seen:
                continue
            seen.add(n)
            imports.append(n)
    imp_idx = {n: i for i, n in enumerate(imports)}

    rel = []
    for img in (il, un, mn):
        for typ, off, name, val in img.relocs:
            if name and name in exported and not val:
                val = exported[name]
                name = None
            if name is not None and name in imp_idx and val == 0:
                rel.append(f"{{{typ},0x{off:X}u,0,{imp_idx[name]}}}")
            else:
                rel.append(f"{{{typ},0x{off:X}u,0x{val:X}u,-1}}")

    # Keep the il2cpp constructor list only. Unity has hundreds of constructors; call JNI_OnLoad instead.
    inits = list(il.init_array)
    exports = []
    for img in (il, un, mn):
        for n, v in sorted(img.exports.items()):
            exports.append((n, v & ~1))

    with open(f"{out}/funcs.h", "w") as f:
        f.write("#pragma once\n")
        f.write("".join(f"void F_{s:X}(void);\n" for s in funcs))
        f.write("".join(f"void imp_{n}(void);\n" for n in imports))
    with open(f"{out}/table.c", "w") as f:
        f.write('#include "rt.h"\n#include "funcs.h"\n\n')
        f.write(f"const uint32_t IMAGE_SIZE=0x{mn.size:X}u;\nconst char IMAGE_NAME[]=\"libil2cpp.img\";\n")
        f.write(f"const uint32_t FUNC_COUNT={len(funcs)};\n")
        f.write("const uint32_t FUNC_ADDR[]={" + ",".join(f"0x{s:X}u" for s in funcs) + "};\n")
        f.write("void (*const FUNC_PTR[])(void)={" + ",".join(f"F_{s:X}" for s in funcs) + "};\n")
        f.write(f"const uint32_t RELOC_COUNT={len(rel)};\nconst reloc_t RELOCS[]={{" + ",".join(rel) + "};\n")
        f.write(f"const uint32_t INIT_COUNT={len(inits)};\n")
        f.write("const uint32_t INIT_ARRAY[]={" + ",".join(f"0x{v:X}u" for v in inits) + "};\n")
        f.write(f"const uint32_t IMPORT_COUNT={len(imports)};\n")
        f.write("const char *const IMPORT_NAME[]={" + ",".join(f'"{n}"' for n in imports) + "};\n")
        for n in imports:
            f.write(f'__attribute__((weak)) void imp_{n}(void){{ rt_missing_import("{n}"); }}\n')
        f.write("void (*const IMPORT_FN[])(void)={" + ",".join(f"imp_{n}" for n in imports) + "};\n")
        f.write(f"const uint32_t EXPORT_COUNT={len(exports)};\n")
        f.write("const export_t EXPORTS[]={" + ",".join(f'{{"{k}",0x{v:X}u}}' for k, v in exports) + "};\n")
    print(f"wrote {out}/table.c image {mn.size} bytes, {len(rel)} relocs, {len(imports)} imports")


if __name__ == "__main__":
    main()
