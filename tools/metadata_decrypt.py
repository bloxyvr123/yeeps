"""Unscramble an xorshift + S-box encrypted il2cpp global-metadata.dat (Unity 6, v39).

Supplied by the host (originally decrypt_animalcompany.py, written for Animal
Company, another Unity Quest game). It finds the scrambling loops in
libil2cpp.so by their instruction pattern, replays them on the metadata,
recovers the section layout and writes a standard v39 file. TrassEngine uses
decrypt() from tools/apk_generic.py; running this file on its own still works
as before. Needs capstone (tools/requirements-buddy-apk.txt).
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN
from capstone.arm64 import ARM64_OP_IMM, ARM64_OP_REG, ARM64_OP_MEM

hi = (1 << 64) - 1
sanity = 0xfab11baf
meta_version = 39

std = [
    ("stringLiterals", 4),
    ("stringLiteralData", None),
    ("strings", None),
    ("events", 24),
    ("properties", 20),
    ("methods", 32),
    ("parameterDefaultValues", 12),
    ("fieldDefaultValues", 12),
    ("fieldAndParameterDefaultValueData", None),
    ("fieldMarshaledSizes", 12),
    ("parameters", 12),
    ("fields", 12),
    ("genericParameters", 14),
    ("genericParameterConstraints", 4),
    ("genericContainers", 16),
    ("nestedTypes", 4),
    ("interfaces", 4),
    ("vtableMethods", 4),
    ("interfaceOffsets", 8),
    ("typeDefinitions", 82),
    ("images", 36),
    ("assemblies", 68),
    ("fieldRefs", 8),
    ("referencedAssemblies", 4),
    ("attributeData", None),
    ("attributeDataRanges", 8),
    ("unresolvedIndirectCallParameterTypes", 4),
    ("unresolvedIndirectCallParameterRanges", 8),
    ("windowsRuntimeTypeNames", 0),
    ("windowsRuntimeStrings", 0),
    ("exportedTypeDefinitions", 4),
]
std_index = {name: i for i, (name, _) in enumerate(std)}
byte_blobs = ("fieldAndParameterDefaultValueData", "attributeData")
locked_names = ("stringLiterals", "stringLiteralData", "strings", "properties", "methods", "fields", "assemblies")


def u32(buf, pos):
    return struct.unpack_from("<I", buf, pos)[0]


def iword(ins):
    return struct.unpack("<I", bytes(ins.bytes))[0]


def s32(v):
    v &= 0xffffffff
    return v - 0x100000000 if v >= 0x80000000 else v


def xor_stream(buf, seed, box):
    x = seed & hi
    out = bytearray(buf)
    b = box
    for i in range(len(out)):
        x ^= (x << 13) & hi
        t = x ^ (x >> 7)
        x = (t ^ (t << 17)) & hi
        out[i] ^= b[((x >> 16) ^ (x >> 8) ^ (x >> 24) ^ t) & 0xff]
    return out


class elf:
    def __init__(self, data):
        self.d = data
        if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
            raise ValueError("libil2cpp is not a 64-bit little-endian elf")
        phoff = struct.unpack_from("<Q", data, 0x20)[0]
        shoff = struct.unpack_from("<Q", data, 0x28)[0]
        phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from("<HHHHH", data, 0x36)
        self.loads = []
        for i in range(phnum):
            p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = struct.unpack_from(
                "<IIQQQQQQ", data, phoff + i * phentsize)
            if p_type == 1 and p_filesz:
                self.loads.append((p_vaddr, p_vaddr + p_filesz, p_offset))
        self.execs = []
        if shoff and shnum:
            names_off = None
            shstr = None
            secs = []
            for i in range(shnum):
                sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size = struct.unpack_from(
                    "<IIQQQQ", data, shoff + i * shentsize)
                secs.append((sh_name, sh_flags, sh_addr, sh_offset, sh_size))
            if shstrndx < len(secs):
                shstr = secs[shstrndx][3]
            if shstr is not None:
                for sh_name, sh_flags, sh_addr, sh_offset, sh_size in secs:
                    end = data.find(b"\x00", shstr + sh_name)
                    nm = data[shstr + sh_name:end].decode("ascii", "replace")
                    if nm == ".text" or (sh_flags & 4 and sh_size):
                        self.execs.append((sh_addr, sh_offset, sh_size))
        if not self.execs:
            for v0, v1, off in self.loads:
                self.execs.append((v0, off, v1 - v0))

    def read(self, va, n):
        for v0, v1, off in self.loads:
            if v0 <= va and va + n <= v1:
                p = off + (va - v0)
                return self.d[p:p + n]
        return None


def reg_num(ins, rid):
    nm = ins.reg_name(rid)
    if nm and len(nm) > 1 and nm[0] in "xw" and nm[1:].isdigit():
        return int(nm[1:])
    return None


def wregs(ins):
    out = []
    try:
        _, w = ins.regs_access()
    except Exception:
        return out
    for rid in w:
        n = reg_num(ins, rid)
        if n is not None and n not in out:
            out.append(n)
    return out


def static_reg(insns, idx, reg, depth=0):
    if depth > 8:
        return None
    j = idx - 1
    while j >= 0:
        ins = insns[j]
        if reg in wregs(ins):
            mn = ins.mnemonic
            ops = ins.operands
            if mn == "adrp" and len(ops) >= 2 and ops[1].type == ARM64_OP_IMM:
                return ops[1].imm & hi
            if mn == "adr" and len(ops) >= 2 and ops[1].type == ARM64_OP_IMM:
                return ops[1].imm & hi
            if mn == "add" and len(ops) == 3 and ops[1].type == ARM64_OP_REG:
                src = reg_num(ins, ops[1].reg)
                if src is None:
                    return None
                base = static_reg(insns, j, src, depth + 1)
                if base is None:
                    return None
                if ops[2].type == ARM64_OP_IMM:
                    return (base + (ops[2].imm & hi)) & hi
                if ops[2].type == ARM64_OP_REG:
                    src2 = reg_num(ins, ops[2].reg)
                    if src2 is None:
                        return None
                    base2 = static_reg(insns, j, src2, depth + 1)
                    if base2 is None:
                        return None
                    return (base + base2) & hi
            if mn == "sub" and len(ops) == 3 and ops[1].type == ARM64_OP_REG and ops[2].type == ARM64_OP_IMM:
                src = reg_num(ins, ops[1].reg)
                if src is None:
                    return None
                base = static_reg(insns, j, src, depth + 1)
                if base is None:
                    return None
                return (base - (ops[2].imm & hi)) & hi
            if mn == "mov" and len(ops) == 2 and ops[1].type == ARM64_OP_REG:
                src = reg_num(ins, ops[1].reg)
                if src is None:
                    return None
                return static_reg(insns, j, src, depth + 1)
            return None
        j -= 1
    return None


def seed_before(insns, top, reg, elfobj=None):
    got = []
    j = top - 1
    while j >= 0 and len(got) < 16:
        ins = insns[j]
        if reg in wregs(ins):
            w = iword(ins)
            if (w & 0xff800000) in (0x52800000, 0x72800000, 0x12800000, 0xd2800000, 0xf2800000, 0x92800000):
                got.append(ins)
            elif elfobj is not None and ins.mnemonic in ("ldr", "ldrsw", "ldrsh", "ldrh", "ldrb") and len(ins.operands) == 2 and ins.operands[1].type == ARM64_OP_MEM and ins.reg_name(ins.operands[1].mem.base) == "pc":
                raw8 = elfobj.read(ins.address + ins.operands[1].mem.disp, 8)
                if raw8 is None or len(raw8) < 8:
                    return None
                return struct.unpack("<Q", raw8)[0]
            else:
                break
        j -= 1
    if not got:
        return None
    got.reverse()
    val = 0
    for ins in got:
        w = iword(ins)
        m = w & 0xff800000
        hw = (w >> 21) & 3
        imm16 = (w >> 5) & 0xffff
        sh = hw * 16
        if m == 0x52800000:
            val = (imm16 << sh) & 0xffffffff
        elif m == 0x72800000:
            val = ((val & ~(0xffff << sh)) | (imm16 << sh)) & 0xffffffff
        elif m == 0x12800000:
            val = (~(imm16 << sh)) & 0xffffffff
        elif m == 0xd2800000:
            val = imm16 << sh
        elif m == 0xf2800000:
            val = ((val & ~(0xffff << sh)) & hi) | (imm16 << sh)
        elif m == 0x92800000:
            val = (~(imm16 << sh)) & hi
    return val & hi


def is_perm(buf):
    if buf is None or len(buf) != 256:
        return False
    seen = bytearray(256)
    for x in buf:
        seen[x] = 1
    return all(seen)


def scan_xorshift(elfobj):
    out = []
    md = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
    md.detail = True
    md.skipdata = True
    for seg_va, seg_off, seg_size in elfobj.execs:
        buf = elfobj.d[seg_off:seg_off + seg_size]
        n = (len(buf) // 4) * 4
        words = struct.unpack_from("<%dI" % (n // 4), buf, 0)
        cnt = len(words)
        i = 0
        while i < cnt - 3:
            w = words[i]
            if (w & 0xff800000) == 0xca000000 and ((w >> 22) & 3) == 0 and ((w >> 10) & 0x3f) == 13:
                x = w & 31
                rn = (w >> 5) & 31
                rm = (w >> 16) & 31
                if rn == x and rm == x and x < 31:
                    a2 = None
                    k = i + 1
                    while k < min(cnt, i + 9):
                        w2 = words[k]
                        if (w2 & 0xff800000) == 0xca000000 and ((w2 >> 22) & 3) == 1 and ((w2 >> 10) & 0x3f) == 7:
                            rn2 = (w2 >> 5) & 31
                            rm2 = (w2 >> 16) & 31
                            if rn2 == x and rm2 == x:
                                a2 = k
                                break
                        k += 1
                    if a2 is not None:
                        x2 = words[a2] & 31
                        a3 = None
                        k = a2 + 1
                        while k < min(cnt, a2 + 9):
                            w3 = words[k]
                            if (w3 & 0xff800000) == 0xca000000 and ((w3 >> 22) & 3) == 0 and ((w3 >> 10) & 0x3f) == 17:
                                rn3 = (w3 >> 5) & 31
                                rm3 = (w3 >> 16) & 31
                                if rn3 == x2 and rm3 == x2:
                                    a3 = k
                                    break
                            k += 1
                        if a3 is not None:
                            out.append(seg_va + 4 * i)
                            i = a3 + 1
                            continue
            i += 1
    return out, md


def find_adjust(insns, lo, top, hreg, target_disp):
    adds = {}
    consts = {}
    for k in range(lo, top):
        ins = insns[k]
        mn = ins.mnemonic
        ops = ins.operands
        wk = wregs(ins)
        if len(wk) == 1 and mn in ("ldr", "ldrsw", "ldrsh") and len(ops) >= 2 and ops[1].type == ARM64_OP_MEM:
            base = reg_num(ins, ops[1].mem.base)
            if base == hreg and ops[1].mem.disp == target_disp:
                adds[wk[0]] = 0
            elif wk[0] in adds:
                del adds[wk[0]]
            continue
        if len(wk) == 1 and mn in ("mov", "movz", "movk", "movn"):
            d = wk[0]
            v = None
            if mn == "mov" and len(ops) == 2 and ops[1].type == ARM64_OP_IMM:
                v = ops[1].imm & 0xffffffff
            elif mn in ("movz", "movn") and len(ops) == 2 and ops[1].type == ARM64_OP_IMM:
                w = iword(ins)
                sh = ((w >> 21) & 3) * 16
                imm16 = (w >> 5) & 0xffff
                v = ((imm16 << sh) if mn == "movz" else (~(imm16 << sh))) & 0xffffffff
            elif mn == "movk" and len(ops) >= 2 and ops[1].type == ARM64_OP_IMM:
                w = iword(ins)
                sh = ((w >> 21) & 3) * 16
                imm16 = (w >> 5) & 0xffff
                if d in consts:
                    v = ((consts[d] & ~(0xffff << sh)) | (imm16 << sh)) & 0xffffffff
            if d in consts:
                del consts[d]
            if d in adds and v is None:
                del adds[d]
            if v is not None:
                consts[d] = v
            continue
        if len(wk) == 1 and mn in ("add", "sub") and len(ops) == 3:
            d = wk[0]
            a = ops[1]
            b = ops[2]
            if d in adds and a.type == ARM64_OP_REG and reg_num(ins, a.reg) == d:
                val = None
                if b.type == ARM64_OP_IMM:
                    val = b.imm & 0xffffffff
                elif b.type == ARM64_OP_REG and reg_num(ins, b.reg) in consts:
                    val = consts[reg_num(ins, b.reg)]
                if val is not None:
                    if mn == "sub":
                        val = (-val) & 0xffffffff
                    adds[d] = (adds[d] + val) & 0xffffffff
                    continue
            if d in consts and a.type == ARM64_OP_REG and reg_num(ins, a.reg) == d and b.type == ARM64_OP_IMM:
                val = b.imm & 0xffffffff
                if mn == "sub":
                    consts[d] = (consts[d] - val) & 0xffffffff
                else:
                    consts[d] = (consts[d] + val) & 0xffffffff
                continue
        for r in wk:
            consts.pop(r, None)
            adds.pop(r, None)
    if adds:
        return s32(list(adds.values())[-1])
    return None


def analyse_group(elfobj, md, hits, region):
    region_va, region_off, region_size = region
    start_va = max(region_va, hits[0] - 0x2000)
    end_va = min(region_va + region_size, hits[-1] + 0x400)
    start_va = (start_va + 3) & ~3
    end_va = (end_va + 3) & ~3
    raw = elfobj.d[region_off + (start_va - region_va):region_off + (end_va - region_va)]
    insns = list(md.disasm(raw, start_va))
    addr_idx = {ins.address: i for i, ins in enumerate(insns)}
    loops = []
    for hv in hits:
        top = addr_idx.get(hv)
        if top is None:
            continue
        x = u32(elfobj.d, region_off + (hv - region_va)) & 31
        end = None
        for k in range(top + 1, min(len(insns), top + 80)):
            ins = insns[k]
            mn = ins.mnemonic
            if mn.startswith("b.") or mn in ("cbz", "cbnz", "tbz", "tbnz"):
                for op in ins.operands:
                    if op.type == ARM64_OP_IMM and op.imm == hv:
                        end = k
                        break
            if end is not None:
                break
        if end is None:
            continue
        seed = seed_before(insns, top, x, elfobj)
        if seed is None:
            continue
        box_addr = None
        box_fallback = None
        for k in range(top, end + 1):
            ins = insns[k]
            if ins.mnemonic == "ldrb" and len(ins.operands) >= 2 and ins.operands[1].type == ARM64_OP_MEM:
                mem = ins.operands[1].mem
                if mem.index == 0:
                    continue
                base = mem.base
                bnum = reg_num(ins, base)
                if bnum is None:
                    continue
                va = static_reg(insns, k, bnum)
                if va is None:
                    continue
                rawb = elfobj.read(va, 256)
                if rawb is None:
                    continue
                if is_perm(rawb):
                    box_addr = va
                    break
                if box_fallback is None:
                    box_fallback = va
        if box_addr is None:
            box_addr = box_fallback
        if box_addr is None:
            continue
        box = elfobj.read(box_addr, 256)
        kind = None
        ctr = None
        bound = None
        for k in range(top, end + 1):
            ins = insns[k]
            if ins.mnemonic == "subs" and len(ins.operands) == 3 and ins.operands[2].type == ARM64_OP_IMM:
                if (ins.operands[2].imm & 0xffffffff) == 1 and ins.operands[0].type == ARM64_OP_REG and ins.operands[1].type == ARM64_OP_REG:
                    a = reg_num(ins, ins.operands[0].reg)
                    b = reg_num(ins, ins.operands[1].reg)
                    if a is not None and a == b:
                        kind = "cnt"
                        ctr = a
                        break
        if kind is None:
            cmp_reg = None
            cmp_imm = None
            for k in range(top, end + 1):
                ins = insns[k]
                if ins.mnemonic == "cmp" and len(ins.operands) == 2 and ins.operands[0].type == ARM64_OP_REG and ins.operands[1].type == ARM64_OP_IMM:
                    cmp_reg = reg_num(ins, ins.operands[0].reg)
                    cmp_imm = ins.operands[1].imm & hi
                    break
            if cmp_reg is not None:
                ctr = cmp_reg
                if cmp_imm == 0:
                    step = False
                    for k in range(top, end + 1):
                        ins = insns[k]
                        if ins.mnemonic in ("sub", "subs", "add", "adds") and len(ins.operands) == 3 and ins.operands[2].type == ARM64_OP_IMM and (ins.operands[2].imm & 0xffffffff) == 1:
                            if reg_num(ins, ins.operands[0].reg) == ctr and reg_num(ins, ins.operands[1].reg) == ctr:
                                step = True
                                break
                    if step:
                        kind = "cnt"
                    else:
                        kind = "const"
                        bound = 0
                else:
                    kind = "const"
                    bound = cmp_imm
        if kind is None:
            continue
        loop = {"addr": hv, "top": top, "end": end, "seed": seed, "box_addr": box_addr, "box": box,
                "kind": kind, "ctr": ctr, "bound": bound, "size_off": None, "add": None}
        if kind == "cnt":
            idx = top
            reg = ctr
            info = None
            for _ in range(6):
                j = idx - 1
                while j >= 0:
                    if reg in wregs(insns[j]):
                        break
                    j -= 1
                if j < 0:
                    break
                ins = insns[j]
                ops = ins.operands
                if ins.mnemonic in ("ldr", "ldrsw", "ldrsh", "ldrsb", "ldrh") and len(ops) >= 2 and ops[1].type == ARM64_OP_MEM:
                    base = reg_num(ins, ops[1].mem.base)
                    info = ("load", base, ops[1].mem.disp)
                    break
                if ins.mnemonic in ("sxtw", "uxtw", "mov") and len(ops) == 2 and ops[1].type == ARM64_OP_REG:
                    src = reg_num(ins, ops[1].reg)
                    if src is None:
                        break
                    reg = src
                    idx = j
                    continue
                break
            if info is None:
                const = static_const_before(insns, top, ctr)
                if const is not None:
                    loop["kind"] = "const"
                    loop["bound"] = const
                else:
                    continue
            else:
                _, hreg, disp = info
                loop["hreg"] = hreg
                loop["size_off"] = disp
                if hreg is None or disp < 0:
                    continue
                slot = disp % 12
                if slot not in (0, 4, 8):
                    continue
                base = disp - slot
                add = None
                off_disp = None
                for rel in (0, 4, 8):
                    if rel == slot:
                        continue
                    cand = find_adjust(insns, max(0, top - 100), top, hreg, base + rel)
                    if cand is not None:
                        add = cand
                        off_disp = base + rel
                        break
                if add is None:
                    continue
                loop["off_disp"] = off_disp
                loop["add"] = add
        loops.append(loop)
    return loops


def static_const_before(insns, idx, reg):
    got = []
    j = idx - 1
    while j >= 0 and len(got) < 16:
        ins = insns[j]
        if reg in wregs(ins):
            w = iword(ins)
            if (w & 0xff800000) in (0x52800000, 0x72800000, 0x12800000, 0xd2800000, 0xf2800000, 0x92800000):
                got.append(ins)
            else:
                break
        j -= 1
    if not got:
        return None
    got.reverse()
    val = 0
    for ins in got:
        w = iword(ins)
        m = w & 0xff800000
        hw = (w >> 21) & 3
        imm16 = (w >> 5) & 0xffff
        sh = hw * 16
        if m == 0x52800000:
            val = (imm16 << sh) & 0xffffffff
        elif m == 0x72800000:
            val = ((val & ~(0xffff << sh)) | (imm16 << sh)) & 0xffffffff
        elif m == 0x12800000:
            val = (~(imm16 << sh)) & 0xffffffff
        elif m == 0xd2800000:
            val = imm16 << sh
        elif m == 0xf2800000:
            val = ((val & ~(0xffff << sh)) & hi) | (imm16 << sh)
        elif m == 0x92800000:
            val = (~(imm16 << sh)) & hi
    return val & hi


def find_loops(so):
    e = elf(so)
    hits, md = scan_xorshift(e)
    if not hits:
        return e, []
    hits.sort()
    groups = []
    cur = [hits[0]]
    for h in hits[1:]:
        if h - cur[-1] > 0x2000:
            groups.append(cur)
            cur = [h]
        else:
            cur.append(h)
    groups.append(cur)
    res = []
    for grp in groups:
        region = None
        for seg in e.execs:
            if seg[0] <= grp[0] < seg[0] + seg[2]:
                region = seg
                break
        if region is None:
            continue
        loops = analyse_group(e, md, grp, region)
        if loops:
            res.append(loops)
    return e, res


def recognise_anchors(secs):
    names = {}
    used = set()
    left = list(secs)
    for a in left:
        name, sz, cnt, blob, field, off = a
        if cnt > 1 and sz == cnt * 32 and "methods" not in names:
            names["methods"] = a
            used.add(id(a))
            break
    left = [a for a in left if id(a) not in used]
    for a in left:
        name, sz, cnt, blob, field, off = a
        if cnt > 1 and sz == cnt * 68 and all(u32(blob, 68 * i) == i for i in range(min(cnt, 8))):
            names["assemblies"] = a
            used.add(id(a))
            break
    left = [a for a in left if id(a) not in used]
    for a in left:
        name, sz, cnt, blob, field, off = a
        if cnt > 1 and sz == cnt * 20:
            ok = True
            tb = None
            for i in range(cnt):
                t = (u32(blob, 20 * i + 16) >> 24) & 0xff
                if t == 0 or (tb is not None and t != tb):
                    ok = False
                    break
                tb = t
            if ok:
                names["properties"] = a
                used.add(id(a))
                break
    left = [a for a in left if id(a) not in used]
    for a in left:
        name, sz, cnt, blob, field, off = a
        if cnt > 1 and sz == cnt * 12:
            ok = True
            tb = None
            for i in range(cnt):
                t = (u32(blob, 12 * i + 8) >> 24) & 0xff
                if t == 0 or (tb is not None and t != tb):
                    ok = False
                    break
                tb = t
            if ok:
                names["fields"] = a
                used.add(id(a))
                break
    left = [a for a in left if id(a) not in used]
    for a in left:
        name, sz, cnt, blob, field, off = a
        if cnt > 1 and sz == cnt * 4:
            vals = struct.unpack_from("<%dI" % min(cnt, 64), blob, 0)
            if all(vals[i] <= vals[i + 1] for i in range(len(vals) - 1)) and vals[0] == 0:
                full = struct.unpack_from("<%dI" % cnt, blob, 0)
                if all(full[i] <= full[i + 1] for i in range(cnt - 1)):
                    mx = full[-1]
                    for b in left:
                        if b is not a and b[1] == mx:
                            names["stringLiterals"] = a
                            names["stringLiteralData"] = b
                            used.add(id(a))
                            used.add(id(b))
                            break
            if "stringLiterals" in names:
                break
    left = [a for a in left if id(a) not in used]
    best = None
    for a in left:
        name, sz, cnt, blob, field, off = a
        n = min(len(blob), 4096)
        if n == 0:
            continue
        pr = sum(1 for x in blob[:n] if 0x20 <= x < 0x7f or x == 0) / n
        if best is None or pr > best[0]:
            best = (pr, a)
    if best is not None and best[0] > 0.85:
        names["strings"] = best[1]
        used.add(id(best[1]))
    return names


def solver(rows, anchors, work, enc_len):
    nrows = len(rows)
    anchor_rows = {field for field, off in anchors.values()}
    assign = [None] * len(std)
    offs = [None] * len(std)
    ctx = {}
    used = set()
    for name, (field, off) in anchors.items():
        si = std_index[name]
        assign[si] = field
        offs[si] = off
        ctx[name] = rows[field]
        used.add(field)

    def fits(i, field, row):
        sz, cnt, _ = row
        name, isz = std[i]
        if isz == 0:
            return sz == 0
        if isz is None:
            return sz > 0 and cnt > 0 and 0 <= sz - cnt <= 64
        return sz > 0 and cnt > 0 and sz == isz * cnt

    cands = []
    for i, (name, isz) in enumerate(std):
        if assign[i] is not None:
            cands.append([assign[i]])
        else:
            cands.append([j for j in range(nrows) if j not in used and fits(i, j, rows[j])])
    forced = set()
    for i, (name, isz) in enumerate(std):
        if assign[i] is None and len(cands[i]) == 1 and cands[i][0] not in used:
            f = cands[i][0]
            assign[i] = f
            used.add(f)
            ctx[name] = rows[f]
            forced.add(i)

    def get(name, idx_):
        r = ctx.get(name)
        return r[idx_] if r is not None else None

    def validate(i, off, field, full):
        name = std[i][0]
        sz, cnt, _ = rows[field]
        if name == "stringLiterals":
            return True
        if sz == 0 or cnt == 0:
            return True
        if off + sz > enc_len:
            return False
        b = work[off:off + sz]
        if name == "events":
            strsize = get("strings", 0)
            mc = get("methods", 1)
            if strsize is None or mc is None:
                return True
            w = struct.unpack("<%di" % (cnt * 6), b)
            tb = None
            for k in range(cnt):
                a0, a1, a2, a3, a4, a5 = w[6 * k:6 * k + 6]
                if not (0 <= a0 < strsize):
                    return False
                if not (0 <= a1 < (1 << 20)):
                    return False
                if not (-1 <= a2 < mc and -1 <= a3 < mc and -1 <= a4 < mc):
                    return False
                t = (a5 >> 24) & 0xff
                if t == 0:
                    return False
                if tb is None:
                    tb = t
                elif t != tb:
                    return False
            return True
        if name == "properties":
            strsize = get("strings", 0)
            mc = get("methods", 1)
            if strsize is None or mc is None:
                return True
            w = struct.unpack("<%di" % (cnt * 5), b)
            tb = None
            for k in range(cnt):
                a0, a1, a2, a3, a4 = w[5 * k:5 * k + 5]
                if not (0 <= a0 < strsize):
                    return False
                if not (-1 <= a1 < mc and -1 <= a2 < mc):
                    return False
                t = (a4 >> 24) & 0xff
                if t == 0:
                    return False
                if tb is None:
                    tb = t
                elif t != tb:
                    return False
            return True
        if name == "parameters":
            strsize = get("strings", 0)
            if strsize is None:
                return True
            w = struct.unpack("<%di" % (cnt * 3), b)
            tb = None
            for k in range(cnt):
                a0, a1, a2 = w[3 * k:3 * k + 3]
                if not (0 <= a0 < strsize):
                    return False
                t = (a1 >> 24) & 0xff
                if t == 0:
                    return False
                if tb is None:
                    tb = t
                elif t != tb:
                    return False
                if not (0 <= a2 < (1 << 20)):
                    return False
            return True
        if name == "parameterDefaultValues":
            pc = get("parameters", 1)
            dd = get("fieldAndParameterDefaultValueData", 0)
            if pc is None or dd is None:
                return True
            w = struct.unpack("<%di" % (cnt * 3), b)
            prev = -1
            for k in range(cnt):
                a0, a1, a2 = w[3 * k:3 * k + 3]
                if not (0 <= a0 < pc):
                    return False
                if not (0 <= a1 < (1 << 20)):
                    return False
                if a2 != -1 and not (0 <= a2 < dd):
                    return False
                if a0 < prev:
                    return False
                prev = a0
            return True
        if name == "fieldDefaultValues":
            fc = get("fields", 1)
            dd = get("fieldAndParameterDefaultValueData", 0)
            if fc is None or dd is None:
                return True
            w = struct.unpack("<%di" % (cnt * 3), b)
            prev = -1
            for k in range(cnt):
                a0, a1, a2 = w[3 * k:3 * k + 3]
                if not (0 <= a0 < fc):
                    return False
                if not (0 <= a1 < (1 << 20)):
                    return False
                if not (0 <= a2 < dd):
                    return False
                if a0 < prev:
                    return False
                prev = a0
            return True
        if name == "fieldMarshaledSizes":
            fc = get("fields", 1)
            if fc is None:
                return True
            w = struct.unpack("<%di" % (cnt * 3), b)
            prev = -1
            for k in range(cnt):
                a0, a1, a2 = w[3 * k:3 * k + 3]
                if not (0 <= a0 < fc):
                    return False
                if not (0 <= a1 < (1 << 20)):
                    return False
                if not (-1 <= a2 <= 1024):
                    return False
                if a0 < prev:
                    return False
                prev = a0
            return True
        if name == "genericParameters":
            hw = struct.unpack_from("<%dH" % (cnt * 7), b, 0)
            prev = -1
            for k in range(cnt):
                v = hw[7 * k]
                if v < prev:
                    return False
                prev = v
            return True
        if name == "genericContainers":
            gp = get("genericParameters", 1)
            mc = get("methods", 1)
            tc = get("typeDefinitions", 1)
            if gp is None or mc is None or tc is None:
                return True
            w = struct.unpack("<%di" % (cnt * 4), b)
            tot = 0
            prev = -1
            lim = max(mc, tc)
            for k in range(cnt):
                a0, a1, a2, a3 = w[4 * k:4 * k + 4]
                if not (0 <= a0 < lim and 1 <= a1 <= 256 and 0 <= a2 <= 1):
                    return False
                if not (0 <= a3 < gp) or a3 < prev:
                    return False
                prev = a3
                tot += a1
            return tot == gp
        if name in ("genericParameterConstraints", "interfaces", "unresolvedIndirectCallParameterTypes"):
            w = struct.unpack("<%di" % cnt, b)
            return all(0 <= v < (1 << 20) for v in w)
        if name in ("nestedTypes", "exportedTypeDefinitions"):
            tc = get("typeDefinitions", 1)
            if tc is None:
                return True
            w = struct.unpack("<%di" % cnt, b)
            return all(0 <= v < tc for v in w)
        if name == "vtableMethods":
            w = struct.unpack("<%dI" % cnt, b)
            big = 0
            for v in w:
                if (1 << 20) <= v < (1 << 24):
                    return False
                if v >= (1 << 24):
                    big += 1
            return big * 10 >= cnt * 9
        if name == "interfaceOffsets":
            w = struct.unpack("<%di" % (cnt * 2), b)
            return all(0 <= w[2 * k] < (1 << 20) and 0 <= w[2 * k + 1] < 4096 for k in range(cnt))
        if name == "fieldRefs":
            fc = get("fields", 1)
            if fc is None:
                return True
            w = struct.unpack("<%di" % (cnt * 2), b)
            prev = -1
            for k in range(cnt):
                a0, a1 = w[2 * k], w[2 * k + 1]
                if not (0 <= a0 < (1 << 20) and 0 <= a1 < fc):
                    return False
                if a0 < prev:
                    return False
                prev = a0
            return True
        if name == "referencedAssemblies":
            ac = get("assemblies", 1)
            if ac is None:
                return True
            w = struct.unpack("<%di" % cnt, b)
            return all(0 <= v < ac for v in w)
        if name == "attributeDataRanges":
            ar = ctx.get("attributeData")
            if ar is None:
                return True
            ad, adc = ar[0], ar[1]
            w = struct.unpack("<%dI" % (cnt * 2), b)
            prev = -1
            for k in range(cnt):
                off2 = w[2 * k + 1]
                if off2 < prev or off2 > ad:
                    return False
                prev = off2
            last = w[2 * cnt - 1]
            return w[1] == 0 and (last == ad or last == adc or 0 <= ad - last <= 64)
        if name == "unresolvedIndirectCallParameterRanges":
            ut = get("unresolvedIndirectCallParameterTypes", 1)
            if ut is None:
                return True
            w = struct.unpack("<%di" % (cnt * 2), b)
            run = 0
            for k in range(cnt):
                a0, a1 = w[2 * k], w[2 * k + 1]
                if a0 != run or a1 <= 0:
                    return False
                run += a1
            return run == ut
        return True

    def cross_check(full):
        td = std_index["typeDefinitions"]
        if offs[td] is None:
            return True
        tdo = offs[td]
        tdc = rows[assign[td]][1]
        buf = work[tdo:tdo + rows[assign[td]][0]]
        sums = {o: 0 for o in (60, 62, 64, 66, 68, 70, 72)}
        for r in range(tdc):
            base = r * 82
            for o in sums:
                sums[o] += struct.unpack_from("<H", buf, base + o)[0]
        want = {60: "properties", 62: "fields", 64: "events", 66: "nestedTypes", 68: "vtableMethods", 70: "interfaces", 72: "interfaceOffsets"}
        for o, nm in want.items():
            if sums[o] != rows[assign[std_index[nm]]][1]:
                return False
        gc_i = std_index["genericContainers"]
        gc_r = rows[assign[gc_i]]
        gbuf = work[offs[gc_i]:offs[gc_i] + gc_r[0]]
        tot = 0
        for k in range(gc_r[1]):
            tot += struct.unpack_from("<i", gbuf, 16 * k + 4)[0]
        if tot != rows[assign[std_index["genericParameters"]]][1]:
            return False
        im_i = std_index["images"]
        im_r = rows[assign[im_i]]
        ibuf = work[offs[im_i]:offs[im_i] + im_r[0]]
        if sum(struct.unpack_from("<i", ibuf, 36 * k + 16)[0] for k in range(im_r[1])) != rows[assign[std_index["exportedTypeDefinitions"]]][1]:
            return False
        as_i = std_index["assemblies"]
        as_r = rows[assign[as_i]]
        abuf = work[offs[as_i]:offs[as_i] + as_r[0]]
        if sum(struct.unpack_from("<i", abuf, 68 * k + 16)[0] for k in range(as_r[1])) != rows[assign[std_index["referencedAssemblies"]]][1]:
            return False
        return True

    sols = []
    nodes = [0]

    def dfs(i, end_prev):
        nodes[0] += 1
        if len(sols) > 2000 or nodes[0] > 200000:
            return
        if i == len(std):
            for j in range(len(std)):
                if not validate(j, offs[j], assign[j], True):
                    return
            if not cross_check(True):
                return
            sols.append((list(assign), list(offs)))
            return
        name, isz = std[i]
        if i == 0:
            row = assign[0]
            offs[0] = anchors["stringLiterals"][1]
            dfs(1, offs[0] + rows[row][0])
            return
        if name in anchors:
            row = assign[i]
            true_off = anchors[name][1]
            gap = true_off - end_prev
            if 0 <= gap <= 7 and true_off % 2 == 0 and all(x == 0 for x in work[end_prev:true_off]):
                dfs(i + 1, true_off + rows[row][0])
            return
        for field in cands[i]:
            if field in used and i not in forced:
                continue
            sz = rows[field][0]
            if sz == 0:
                gaps = [0]
            else:
                gaps = range(0, 8)
            for gap in gaps:
                off = end_prev + gap
                if off % 2:
                    continue
                if gap and any(x != 0 for x in work[end_prev:off]):
                    break
                assign[i] = field
                offs[i] = off
                ctx[name] = rows[field]
                if validate(i, off, field, False):
                    if field not in used:
                        used.add(field)
                        dfs(i + 1, off + sz)
                        used.discard(field)
                    else:
                        dfs(i + 1, off + sz)
                if i in forced:
                    ctx[name] = rows[assign[i]]
                else:
                    ctx.pop(name, None)
                    assign[i] = None
                    offs[i] = None
                if len(sols) > 2000 or nodes[0] > 200000:
                    return

    dfs(0, 0)
    return sols


def recover(enc, so):
    e, groups = find_loops(so)
    for loops in groups:
        for hloop in loops:
            if hloop["kind"] != "const":
                continue
            hs = hloop["bound"]
            if hs < 12 or hs > 8192 or hs % 12:
                continue
            nrows = hs // 12
            if nrows < 8 or nrows > 1024:
                continue
            if hs > len(enc):
                continue
            head = bytes(xor_stream(enc[:hs], hloop["seed"], hloop["box"]))
            rawrows = [struct.unpack_from("<iii", head, 12 * i) for i in range(nrows)]
            dyn = [sl for sl in loops if sl is not hloop and sl["kind"] == "cnt" and sl.get("add") is not None and sl.get("off_disp") is not None]
            if not dyn:
                continue
            sslot = dyn[0]["size_off"] % 12
            oslot = dyn[0]["off_disp"] % 12
            if sslot == oslot or sslot not in (0, 4, 8) or oslot not in (0, 4, 8):
                continue
            cslot = 12 - sslot - oslot
            si_, oi_, ci_ = sslot // 4, oslot // 4, cslot // 4
            orders = [[(rr[si_], rr[ci_], rr[oi_]) for rr in rawrows]]
            for rows in orders:
                if any(sz < 0 or cnt < 0 or off < -(1 << 20) or off > len(enc) + (1 << 20) for sz, cnt, off in rows):
                    continue
                work = bytearray(enc)
                secs = []
                for sl in loops:
                    if sl is hloop or sl["kind"] != "cnt":
                        continue
                    if sl["size_off"] is None or sl["add"] is None:
                        continue
                    if sl["size_off"] % 12 != sslot or sl.get("off_disp", -1) % 12 != oslot:
                        continue
                    field = (sl["size_off"] - sslot) // 12
                    if not (0 <= field < nrows):
                        continue
                    sz, cnt, off = rows[field]
                    if sz <= 0 or cnt < 0:
                        continue
                    src = off + sl["add"]
                    if src < 0 or src + sz > len(enc):
                        continue
                    blob = bytes(xor_stream(work[src:src + sz], sl["seed"], sl["box"]))
                    work[src:src + sz] = blob
                    secs.append((field, sz, cnt, src, blob, sl))
                if len(secs) < 4:
                    continue
                anchor_list = []
                for field, sz, cnt, src, blob, sl in secs:
                    anchor_list.append(("x", sz, cnt, blob, field, src))
                names = recognise_anchors(anchor_list)
                if "stringLiterals" not in names or len(names) != len(secs):
                    continue
                anchors = {}
                for nm in names:
                    an = names[nm]
                    anchors[nm] = (an[4], an[5])
                if len({anchors[nm][0] for nm in anchors}) != len(anchors):
                    continue
                sols = solver(rows, anchors, work, len(enc))
                if not sols:
                    continue
                assign, offs = sols[0]
                seen_layouts = set()
                for a_, o_ in sols:
                    seen_layouts.add(tuple((std[i][0], o_[i], rows[a_[i]][0], rows[a_[i]][1]) for i in range(len(std))))
                lock_info = {}
                for field, sz, cnt, src, blob, sl in secs:
                    lock_info[field] = sl
                return {"rows": rows, "assign": assign, "offs": offs, "work": work, "head": head,
                        "hloop": hloop, "secs": secs, "anchors": anchors, "names": names,
                        "nsol": len(seen_layouts), "lock_info": lock_info, "box_addr": hloop["box_addr"],
                        "head_seed": hloop["seed"], "head_size": hs}
    return None


def pick_zip_meta_entry(z, meta):
    names = z.namelist()
    metas = [n for n in names if n.replace("\\", "/").lower().endswith("global-metadata.dat") and not n.endswith("/")]
    metas.sort(key=lambda n: (0 if n.replace("\\", "/").lower() == "assets/bin/data/managed/metadata/global-metadata.dat" else 1, len(n)))
    for n in metas:
        if z.read(n) == meta:
            return n
    return None


def pick_zip(apk):
    if not apk or not os.path.isfile(apk) or not zipfile.is_zipfile(apk):
        return None
    return apk


def find_inputs(src):
    meta_cands = []
    so_cands = []
    if os.path.isdir(src):
        try:
            top_apks = [os.path.join(src, f) for f in sorted(os.listdir(src))
                        if f.lower().endswith(".apk") and "unencrypted-metadata" not in f.lower()
                        and os.path.isfile(os.path.join(src, f))]
        except OSError:
            top_apks = []
        if len(top_apks) == 1 and zipfile.is_zipfile(top_apks[0]):
            src = os.path.abspath(top_apks[0])
    if os.path.isdir(src):
        for root, dirs, files in os.walk(src):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for f in files:
                low = f.lower()
                full = os.path.join(root, f)
                if low == "global-metadata.dat":
                    meta_cands.append((0, full))
                elif low.endswith(".dat") and low.startswith("global-metadata") and "decrypted" not in low:
                    meta_cands.append((1, full))
                elif low == "libil2cpp.so":
                    so_cands.append((full, full))
        if not meta_cands:
            try:
                many = [f for f in sorted(os.listdir(src)) if f.lower().endswith(".apk") and "unencrypted-metadata" not in f.lower()]
            except OSError:
                many = []
            if len(many) > 1:
                raise SystemExit("several apks in " + src + ", pass the one you want: " + ", ".join(many))
            raise SystemExit("no global-metadata.dat found under " + src)
        if not so_cands:
            raise SystemExit("no libil2cpp.so found under " + src)
        meta_cands.sort(key=lambda x: (x[0], len(x[1]), x[1]))
        meta = None
        meta_path = None
        first_path = None
        for _, cand in meta_cands:
            with open(cand, "rb") as f:
                blob = f.read()
            if first_path is None:
                first_path = cand
            if blob[:4] != struct.pack("<I", sanity):
                meta = blob
                meta_path = cand
                break
        if meta is None:
            raise SystemExit("global-metadata.dat is already decrypted and no encrypted copy was found: " + str(first_path))
        so_cands.sort(key=lambda x: (0 if "arm64-v8a" in x[0].replace("\\", "/").lower() else 1, x[0]))
        so_path = so_cands[0][0]
        with open(so_path, "rb") as f:
            so = f.read()
        apk = None
        apks = [os.path.join(src, f) for f in os.listdir(src) if f.lower().endswith(".apk") and os.path.isfile(os.path.join(src, f))]
        if len(apks) == 1:
            apk = apks[0]
        meta_entry = None
        if apk:
            try:
                with zipfile.ZipFile(apk) as z:
                    meta_entry = pick_zip_meta_entry(z, meta)
            except Exception:
                meta_entry = None
        out_default = os.path.join(os.path.dirname(meta_path), "decrypted")
        return {"meta": meta, "meta_label": meta_path, "so": so, "so_label": so_path,
                "out_default": out_default, "apk": apk, "meta_entry": meta_entry}
    if os.path.isfile(src) and zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            names = z.namelist()
            metas = [n for n in names if n.replace("\\", "/").lower().endswith("global-metadata.dat") and not n.endswith("/")]
            sos = [n for n in names if n.replace("\\", "/").lower().split("/")[-1] == "libil2cpp.so"]
            if not metas:
                raise SystemExit("no global-metadata.dat in " + src)
            if not sos:
                raise SystemExit("no libil2cpp.so in " + src)
            metas.sort(key=lambda n: (0 if n.replace("\\", "/").lower() == "assets/bin/data/managed/metadata/global-metadata.dat" else 1, len(n)))
            sos.sort(key=lambda n: (0 if "arm64-v8a" in n.lower() else 1, len(n)))
            meta = z.read(metas[0])
            so = z.read(sos[0])
            meta_label = metas[0]
            so_label = sos[0]
        if meta[:4] == struct.pack("<I", sanity):
            raise SystemExit("metadata in " + src + " is already decrypted")
        base = os.path.splitext(os.path.basename(src))[0]
        out_default = os.path.join(os.path.dirname(os.path.abspath(src)), base + "-decrypted")
        return {"meta": meta, "meta_label": meta_label, "so": so, "so_label": so_label,
                "out_default": out_default, "apk": os.path.abspath(src), "meta_entry": meta_label}
    if os.path.isfile(src):
        with open(src, "rb") as f:
            head = f.read(4)
        if head == b"\x7fELF":
            raise SystemExit("give the apk or the folder, not libil2cpp.so alone")
        with open(src, "rb") as f:
            meta = f.read()
        here = os.path.dirname(os.path.abspath(src))
        found_so = None
        for root, dirs, files in os.walk(here):
            for f in files:
                if f.lower() == "libil2cpp.so":
                    found_so = os.path.join(root, f)
                    break
            if found_so:
                break
        if not found_so:
            raise SystemExit("no libil2cpp.so found next to " + src)
        with open(found_so, "rb") as f:
            so = f.read()
        apk = None
        apks = [os.path.join(here, f) for f in os.listdir(here) if f.lower().endswith(".apk") and os.path.isfile(os.path.join(here, f))]
        if len(apks) == 1:
            apk = apks[0]
        meta_entry = None
        if apk:
            try:
                with zipfile.ZipFile(apk) as z:
                    meta_entry = pick_zip_meta_entry(z, meta)
            except Exception:
                meta_entry = None
        return {"meta": meta, "meta_label": src, "so": so, "so_label": found_so,
                "out_default": os.path.join(here, "decrypted"), "apk": apk, "meta_entry": meta_entry}
    raise SystemExit("cannot read " + src)


def is_sig(name):
    u = name.upper()
    if not u.startswith("META-INF/"):
        return False
    return u == "META-INF/MANIFEST.MF" or u.endswith((".SF", ".RSA", ".DSA", ".EC"))


def rebuild_apk(apk_path, meta_entry, meta, out_path):
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(apk_path) as zin, zipfile.ZipFile(out_path, "w", allowZip64=True) as zout:
        for info in zin.infolist():
            name = info.filename
            if is_sig(name):
                continue
            data = meta if name == meta_entry else zin.read(info)
            zi = zipfile.ZipInfo(name, date_time=info.date_time)
            zi.compress_type = info.compress_type
            zi.external_attr = info.external_attr
            zi.internal_attr = info.internal_attr
            zi.create_system = info.create_system
            zout.writestr(zi, data)
    return out_path


def find_tools():
    here = os.path.dirname(os.path.abspath(__file__))
    cands = []
    for key in ("APKDEOBF_TOOLS", "apkdeobf_tools"):
        if os.environ.get(key):
            cands.append(os.environ[key])
    cands += [
        os.path.join(here, "tools"),
        os.path.join(os.path.dirname(here), "tools"),
        r"A:\APK Deobfuscator\tools",
    ]
    for c in cands:
        if not os.path.isdir(c):
            continue
        jars = [f for f in os.listdir(c) if f.lower().startswith("uber-apk-signer") and f.lower().endswith(".jar")]
        ks = os.path.join(c, "debug.keystore")
        if jars and os.path.isfile(ks):
            return os.path.join(c, sorted(jars)[0]), ks
    return None, None


def sign_apk(unsigned, work_dir, signer, keystore):
    java = shutil.which("java")
    if not java:
        raise RuntimeError("java not found on path")
    before = set(os.listdir(work_dir))
    cmd = [java, "-Xmx2g", "-jar", signer, "--apks", unsigned,
           "--ks", keystore, "--ksAlias", "androiddebugkey",
           "--ksPass", "android", "--ksKeyPass", "android", "--allowResign"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=3600)
    after = set(os.listdir(work_dir))
    text = proc.stdout or ""
    if proc.returncode != 0:
        raise RuntimeError("signer failed (" + str(proc.returncode) + ")\n" + text[-2000:])
    cands = [os.path.join(work_dir, n) for n in (after - before)
             if n.lower().endswith(".apk") and os.path.abspath(os.path.join(work_dir, n)) != os.path.abspath(unsigned)]
    if not cands:
        cands = [os.path.join(work_dir, n) for n in after
                 if n.lower().endswith(".apk") and "signed" in n.lower() and os.path.abspath(os.path.join(work_dir, n)) != os.path.abspath(unsigned)]
    if not cands:
        raise RuntimeError("signer produced no signed apk\n" + text[-2000:])
    cands.sort(key=os.path.getmtime, reverse=True)
    return cands[0], text


def verify_apk(signed, source, meta_entry, meta_sha):
    rep = {"ok": False}
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(signed) as b:
        an = {i.filename for i in a.infolist()}
        bn = {i.filename for i in b.infolist()}
        rep["new_entries"] = sorted(bn - an)
        rep["removed_entries"] = sorted(an - bn)
        changed = []
        for n in sorted(an & bn):
            if n.upper().startswith("META-INF/"):
                continue
            if hashlib.sha256(a.read(n)).digest() != hashlib.sha256(b.read(n)).digest():
                changed.append(n)
        rep["changed_entries"] = changed
        rep["zip_test"] = b.testzip()
        rep["metadata_entry"] = meta_entry
        rep["metadata_sha256"] = hashlib.sha256(b.read(meta_entry)).hexdigest() if meta_entry in bn else None
        rep["metadata_matches"] = rep["metadata_sha256"] == meta_sha
        rep["ok"] = (rep["zip_test"] is None and rep["metadata_matches"] and changed == [meta_entry])
    rep["size"] = os.path.getsize(signed)
    h = hashlib.sha256()
    with open(signed, "rb") as f:
        while True:
            chunk = f.read(1 << 22)
            if not chunk:
                break
            h.update(chunk)
    rep["sha256"] = h.hexdigest()
    return rep


def do_rebuild(apk, meta_entry, meta, out_dir, sign=True):
    base = os.path.splitext(os.path.basename(apk))[0]
    rdir = os.path.join(out_dir, "rebuild")
    os.makedirs(rdir, exist_ok=True)
    unsigned = os.path.join(rdir, base + "-unencrypted-metadata-unsigned.apk")
    rebuild_apk(apk, meta_entry, meta, unsigned)
    print("rebuilt unsigned", unsigned)
    res = {"unsigned": unsigned, "signed": None, "verify": None}
    if not sign:
        return res
    signer, keystore = find_tools()
    if not signer:
        print("signer not found (set APKDEOBF_TOOLS to the tools folder), left unsigned apk")
        return res
    signed_tmp, text = sign_apk(unsigned, rdir, signer, keystore)
    final = os.path.join(rdir, base + "-unencrypted-metadata.apk")
    if os.path.exists(final):
        os.remove(final)
    os.replace(signed_tmp, final)
    for extra in (signed_tmp + ".idsig", final + ".idsig"):
        if os.path.exists(extra):
            os.remove(extra)
    res["signed"] = final
    rep = verify_apk(final, apk, meta_entry, hashlib.sha256(meta).hexdigest())
    res["verify"] = rep
    print("signed", final)
    print("verified", rep["ok"], "size", rep["size"], "sha256", rep["sha256"])
    if not rep["ok"]:
        print("warning: verification had unexpected entries or metadata mismatch")
    return res


def main(src, out_dir, rebuild=True, sign=True):
    got = find_inputs(src)
    enc = got["meta"]
    meta_label = got["meta_label"]
    so = got["so"]
    so_label = got["so_label"]
    if out_dir is None:
        out_dir = got["out_default"]
    res = recover(enc, so)
    if res is None:
        sys.exit("could not find the xorshift loader or recover the metadata layout in " + so_label)
    rows = res["rows"]
    assign = res["assign"]
    offs = res["offs"]
    work = res["work"]
    head = res["head"]
    n = len(std)
    new_head = 8 + 12 * n
    found = []
    for i, (name, _) in enumerate(std):
        sz, cnt, _ = rows[assign[i]]
        found.append((name, offs[i], sz, cnt))
    start = found[0][1]
    end = found[-1][1] + found[-1][2]
    move = start - new_head
    out = bytearray(new_head) + bytes(work[start:end])
    struct.pack_into("<II", out, 0, sanity, meta_version)
    for i, (name, off, sz, cnt) in enumerate(found):
        struct.pack_into("<iii", out, 8 + 12 * i, off - move, sz, cnt)
    if len(out) >= 8:
        s, v = struct.unpack_from("<II", out, 0)
        if s != sanity or v != meta_version:
            sys.exit("bad output header")
    os.makedirs(out_dir, exist_ok=True)
    meta_path = os.path.join(out_dir, "global-metadata.decrypted.dat")
    with open(meta_path, "wb") as f:
        f.write(out)
    with open(os.path.join(out_dir, "global-metadata.original-encrypted.dat"), "wb") as f:
        f.write(enc)
    with open(os.path.join(out_dir, "custom-header.decrypted.bin"), "wb") as f:
        f.write(head)
    sha = hashlib.sha256(out).hexdigest()
    locks = {}
    for field, sz, cnt, src_, blob, sl in res["secs"]:
        locks[field] = sl
    info = {
        "scheme": "xorshift-sbox",
        "marker": enc[:4].hex(),
        "version": meta_version,
        "source": meta_label,
        "libil2cpp": so_label,
        "encrypted_size": len(enc),
        "encrypted_sha256": hashlib.sha256(enc).hexdigest(),
        "decrypted_size": len(out),
        "decrypted_sha256": sha,
        "box_addr": hex(res["box_addr"]),
        "head_seed": hex(res["head_seed"]),
        "header_size": res["head_size"],
        "triplets": len(rows),
        "locked": {str(field): {"triplet": field, "add": sl["add"], "seed": hex(sl["seed"]), "box_addr": hex(sl["box_addr"])}
                   for field, sl in locks.items()},
        "sections": {},
        "cut": {"head": [0, start], "tail": [end, len(enc)]},
    }
    for name, off, sz, cnt in found:
        info["sections"][name] = {"offset": off - move, "size": sz, "count": cnt, "old_offset": off}
    print("saved", meta_path)
    print("size", len(out))
    print("sha256", sha)
    print("layout options", res["nsol"])
    if res["nsol"] > 1:
        print("more than one layout matched, using the first")
    if rebuild and got["apk"] and got["meta_entry"]:
        try:
            info["rebuild"] = do_rebuild(got["apk"], got["meta_entry"], bytes(out), out_dir, sign=sign)
        except Exception as exc:
            info["rebuild"] = {"error": str(exc)}
            print("rebuild failed:", exc)
    elif rebuild:
        print("no source apk paired with the metadata, skipped apk rebuild")
    with open(os.path.join(out_dir, "decrypt_report.json"), "w") as f:
        json.dump(info, f, indent=2)
    for name, off, sz, cnt in found:
        print("  %-42s %9d %9d %8d" % (name, off - move, sz, cnt))


def decrypt(enc: bytes, so: bytes) -> bytes:
    """Encrypted metadata + its libil2cpp.so -> a standard v39 global-metadata.dat.
    Raises ValueError when the loader or the layout can't be recovered."""
    res = recover(enc, so)
    if res is None:
        raise ValueError("could not find the xorshift loader or recover the metadata layout in libil2cpp.so")
    rows, assign, offs, work = res["rows"], res["assign"], res["offs"], res["work"]
    found = [(name, offs[i], rows[assign[i]][0], rows[assign[i]][1]) for i, (name, _) in enumerate(std)]
    new_head = 8 + 12 * len(std)
    start, end = found[0][1], found[-1][1] + found[-1][2]
    move = start - new_head
    out = bytearray(new_head) + bytes(work[start:end])
    struct.pack_into("<II", out, 0, sanity, meta_version)
    for i, (name, off, sz, cnt) in enumerate(found):
        struct.pack_into("<iii", out, 8 + 12 * i, off - move, sz, cnt)
    return bytes(out)


if __name__ == "__main__":
    usage = "usage: python decrypt_animalcompany.py <apk-or-folder> [out_dir] [--no-rebuild] [--no-sign]"
    args = sys.argv[1:]
    pos = []
    rebuild = True
    sign = True
    for a in args:
        if a == "--no-rebuild":
            rebuild = False
        elif a == "--no-sign":
            sign = False
        elif a in ("-h", "--help"):
            sys.exit(usage)
        else:
            pos.append(a)
    if len(pos) not in (1, 2):
        sys.exit(usage)
    main(pos[0], pos[1] if len(pos) == 2 else None, rebuild=rebuild, sign=sign)
