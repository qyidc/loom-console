#!/usr/bin/env python
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 qyidc
# -*- coding: utf-8 -*-
"""
GGUF → Loom 算子包生成器
========================
职责:
  * 解析任意 GGUF 头（架构 / 几何 / 量化 / 上下文 / 词表 / chat 模板）
  * 在本地 Loom 包中找同架构模板（program/*.loom + weights.loom + llm_config.json）
  * 模板复用生成完整模型包（model.json + llm_config.json + program/ + 权重硬链接）
  * 仓库检索（HuggingFace / ModelScope）

用法（独立调试）:
  python ggufgen.py info  <模型.gguf>
  python ggufgen.py gen   <模型.gguf> <输出目录> [包名]
  python ggufgen.py find  <arch> <扫描目录...>
"""
import json
import os
import re
import shutil
import time
import struct
import urllib.parse
import urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

# ---------------------------------------------------------------- GGUF 头解析
GGUF_FILE_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 6: "Q5_0", 7: "Q5_1",
    8: "Q8_0", 9: "Q8_1", 10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M",
    13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M",
    18: "Q6_K", 19: "Q8_K", 20: "IQ2_XXS", 21: "IQ2_XS", 22: "IQ3_XXS",
    23: "IQ1_S", 24: "IQ4_NL", 25: "IQ3_S", 26: "IQ2_S", 27: "IQ4_XS",
    28: "I8", 29: "I16", 30: "I32", 31: "I64", 32: "F64", 33: "IQ1_M",
    34: "BF16", 35: "Q4_0_4_4", 36: "Q4_0_4_8", 37: "Q4_0_8_8",
    38: "TQ1_0", 39: "TQ2_0", 40: "MXFP4",
}


class GGUFReader:
    def __init__(self, path):
        self.path = str(path)
        self.f = open(self.path, "rb")
        magic = self.f.read(4)
        if magic != b"GGUF":
            raise ValueError("不是 GGUF 文件: %s" % self.path)
        (self.version,) = struct.unpack("<I", self.f.read(4))
        (self.tensor_count,) = struct.unpack("<Q", self.f.read(8))
        (self.kv_count,) = struct.unpack("<Q", self.f.read(8))
        self.kv = {}
        self.tensors = []  # (name, dims, type, offset)

    def read_str(self):
        (n,) = struct.unpack("<Q", self.f.read(8))
        return self.f.read(n).decode("utf-8", "replace")

    def read_val(self, t):
        f = self.f
        if t == 0:
            return f.read(1)[0]
        if t == 1:
            return struct.unpack("<b", f.read(1))[0]
        if t == 2:
            return struct.unpack("<H", f.read(2))[0]
        if t == 3:
            return struct.unpack("<h", f.read(2))[0]
        if t == 4:
            return struct.unpack("<I", f.read(4))[0]
        if t == 5:
            return struct.unpack("<i", f.read(4))[0]
        if t == 6:
            return struct.unpack("<f", f.read(4))[0]
        if t == 7:
            return f.read(1)[0] != 0
        if t == 8:
            return self.read_str()
        if t == 9:
            (et,) = struct.unpack("<I", f.read(4))
            (n,) = struct.unpack("<Q", f.read(8))
            vals = []
            cap = 4096
            for i in range(n):
                if i < cap:
                    vals.append(self.read_val(et))
                else:
                    self.read_val(et)
            return {"__array__": True, "n": n, "vals": vals}
        if t == 10:
            return struct.unpack("<Q", f.read(8))[0]
        if t == 11:
            return struct.unpack("<q", f.read(8))[0]
        if t == 12:
            return struct.unpack("<d", f.read(8))[0]
        raise ValueError("未知 GGUF 类型 %d" % t)

    def parse(self, want_tensors=True):
        for _ in range(self.kv_count):
            k = self.read_str()
            (t,) = struct.unpack("<I", self.f.read(4))
            self.kv[k] = self.read_val(t)
        if want_tensors:
            for _ in range(self.tensor_count):
                name = self.read_str()
                (n_dims,) = struct.unpack("<I", self.f.read(4))
                dims = struct.unpack("<" + "Q" * n_dims, self.f.read(8 * n_dims))
                (t,) = struct.unpack("<I", self.f.read(4))
                (off,) = struct.unpack("<Q", self.f.read(8))
                self.tensors.append((name, dims, t, off))
        return self

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


def parse_gguf(path):
    r = GGUFReader(path)
    try:
        return r.parse()
    finally:
        r.close()


# 哪些 MTP/侧车权重格式能被 loom 的 nextn 头直接吃（f16/bf16/f32/Q8_0）。
# 实测：Q4_K_M 的 mtp 文件权重只有 f16 预期的一半大小，注册时报
#   weight 'blk.N.nextn.eh_proj.weight' requires 8912896 bytes ... entry has 4718592
_MTP_OK_TYPES = {0, 1, 7, 32}  # F32 / F16 / Q8_0 / BF16


def _mtp_acceptable(path):
    """MTP 侧车能否被 Loom 的 nextn 头直接使用：返回 (bool, 说明)。"""
    try:
        g = parse_gguf(path)
    except Exception as e:
        return False, "读取失败: %s" % e
    ft = (getattr(g, "kv", {}) or {}).get("general.file_type")
    try:
        ft = int(ft)
    except Exception:
        return False, "无法确定量化类型"
    if ft in _MTP_OK_TYPES:
        return True, "file_type=%d" % ft
    return False, "file_type=%d（只有 F16/BF16/F32/Q8_0 的 MTP 头可用，K-quant 会因权重尺寸不符被引擎拒绝）" % ft


def _tensor_dims(tensors, name):
    for n, dims, _t, _o in tensors:
        if n == name:
            return list(dims)
    return None


def gguf_meta(path):
    """提取用于 Loom 包生成的模型元数据。"""
    g = parse_gguf(path)
    kv = g.kv
    arch = str(kv.get("general.architecture") or "").strip()

    def gi(key, default=None):
        if arch and ("%s.%s" % (arch, key)) in kv:
            return kv["%s.%s" % (arch, key)]
        return kv.get(key, default)

    tokens = kv.get("tokenizer.ggml.tokens")
    if isinstance(tokens, dict):
        vocab = tokens.get("n")
    elif isinstance(tokens, list) and tokens:
        vocab = len(tokens)
    else:
        vocab = None
    # 主模型 vs 辅助 GGUF（MTP head / mmproj 单独文件）：看主权重张量
    names = [n for n, _d, _t, _o in g.tensors]
    is_main = any(n == "token_embd.weight" or n.startswith("blk.0.") for n in names)
    sidecars = []
    try:
        for f in sorted(Path(path).parent.glob("*.gguf")):
            b = f.name.lower()
            if b == Path(path).name.lower():
                continue
            if b.startswith("mmproj") or "mmproj" in b or b.startswith("mtp-") or b.startswith("nextn-"):
                sidecars.append(f.name)
    except Exception:
        pass
    hidden = gi("embedding_length")
    heads = gi("attention.head_count")
    # head_dim：GGUF 标准 key_length 最可靠（Qwen4 为 256，与 Loom 包 head_dim 一致）
    head_dim = gi("attention.key_length") or gi("attention.value_length")
    if not head_dim:
        qd = _tensor_dims(g.tensors, "blk.0.attn_q.weight") or _tensor_dims(g.tensors, "blk.0.attn_qkv.weight")
        if qd and len(qd) >= 2 and heads:
            head_dim = int(qd[1]) // int(heads)
    # 是否自带 MTP/NextN 头：block_count 含 nextn 层，主模型层数 = block_count - nextn
    nextn = gi("nextn_predict_layers") or kv.get("nextn_predict_layers") or 0
    try:
        nextn = int(nextn)
    except Exception:
        nextn = 0
    block_count = gi("block_count") or 0
    try:
        block_count = int(block_count)
    except Exception:
        block_count = 0
    layers = block_count - nextn if block_count else None
    mtp_layer = "blk.%d." % (block_count - 1) if block_count else None
    has_mtp = bool(nextn) and bool(mtp_layer) and any(n.startswith(mtp_layer) for n, _d, _t, _o in g.tensors)
    ft = kv.get("general.file_type")
    return {
        "path": str(path),
        "file_size": os.path.getsize(path),
        "file_name": os.path.basename(path),
        "version": g.version,
        "arch": arch,
        "name": kv.get("general.name") or "",
        "block_count": block_count,
        "nextn": nextn,
        "layers": layers,
        "hidden": hidden,
        "ffn": gi("expert_feed_forward_length") or gi("feed_forward_length"),
        "experts": gi("expert_count"),
        "experts_used": gi("expert_used_count"),
        "heads": heads,
        "kv_heads": gi("attention.head_count_kv"),
        "head_dim": head_dim,
        "context": gi("context_length"),
        "rms_eps": gi("attention.layer_norm_rms_epsilon"),
        "rope_theta": gi("rope.freq_base"),
        "rope_type": kv.get("general.rope_type") or gi("rope.type"),
        "sliding_window": gi("attention.sliding_window"),
        "tied_embeddings": bool(kv.get("embedding.tie_embeddings") or gi("tie_embeddings", False)),
        "vocab": vocab,
        "bos": kv.get("tokenizer.ggml.bos_token_id"),
        "eos": kv.get("tokenizer.ggml.eos_token_id"),
        "pad": kv.get("tokenizer.ggml.padding_token_id"),
        "file_type": ft,
        "quant": GGUF_FILE_TYPES.get(ft) if isinstance(ft, int) else None,
        "tensor_count": g.tensor_count,
        "has_mtp": bool(has_mtp),
        "is_main": bool(is_main),
        "sidecars": sidecars,
        "has_chat_template": bool(kv.get("tokenizer.chat_template")),
        "chat_template": kv.get("tokenizer.chat_template") or "",
        "has_vision_sidecar": False,
        "tokenizer_model": kv.get("tokenizer.ggml.model"),
    }


# ---------------------------------------------------------------- 模板查找
def _iter_package_dirs(dirs):
    """展开 HF 缓存与直接包目录，产出 (包目录, 展示前缀)。"""
    for base in dirs:
        base = Path(base).expanduser()
        try:
            base = base.resolve()
        except Exception:
            pass
        if not base.is_dir():
            continue
        if (base / "model.json").is_file():
            yield base, ""
        # 直接放在 templates 下的包目录（非 HF 缓存的 models--xxx 结构）
        for sub in base.iterdir():
            if sub.is_dir() and not sub.name.startswith("models--") and (sub / "model.json").is_file():
                yield sub, sub.name
        for d in base.glob("models--*"):
            snaps = d / "snapshots"
            if not snaps.is_dir():
                continue
            prefix = d.name.replace("models--", "").replace("--", "/")
            for snap in snaps.iterdir():
                if snap.is_dir():
                    yield snap, prefix


def list_templates(dirs):
    """列出可作模板的本地 Loom 包（有 program/*.loom 与 llm_config.json）。"""
    out = []
    seen = set()
    for snap, prefix in _iter_package_dirs(dirs):
        key = str(snap.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        progs = sorted(snap.glob("program/*.loom")) if (snap / "program").is_dir() else []
        cfg = None
        try:
            if (snap / "llm_config.json").is_file():
                cfg = json.loads((snap / "llm_config.json").read_text("utf-8"))
        except Exception:
            cfg = None
        if not progs or not cfg:
            continue
        params = snap / "parameter"
        weights = params.is_dir() and any(f.is_file() and f.stat().st_size > 1_000_000_000 for f in params.iterdir())
        mj = {}
        try:
            if (snap / "model.json").is_file():
                mj = json.loads((snap / "model.json").read_text("utf-8"))
        except Exception:
            pass
        out.append(
            {
                "path": str(snap),
                "prefix": prefix,
                "arch": cfg.get("arch") or "",
                "name": (mj.get("model") or {}).get("name") or cfg.get("name") or snap.name,
                "programs": len(progs),
                "has_weights": bool(weights),
                "has_head_weights": (snap / "head_weights.loom").is_file(),
                "has_tokenizer": (snap / "tokenizer.json").is_file(),
                "has_mtp_mmproj": bool(list(params.glob("mtp-*.gguf")) if params.is_dir() else []),
                "has_mmproj": bool(list(params.glob("mmproj-*.gguf")) if params.is_dir() else []),
            }
        )
    out.sort(key=lambda x: (x["arch"], not x["has_weights"], x["path"]))
    return out


def _tpl_geom(pkg_dir):
    """读模板 llm_config 的关键几何，用于与 GGUF 元数据匹配选模板。"""
    try:
        cfg = json.loads((Path(pkg_dir) / "llm_config.json").read_text("utf-8"))
        return {"hidden": cfg.get("hidden"), "layers": cfg.get("layers"),
                "vocab": cfg.get("vocab"), "kv_heads": cfg.get("kv_heads")}
    except Exception:
        return {}


def _tpl_has_drafter(pkg_dir):
    try:
        return any(p.suffix == ".gguf" for p in Path(pkg_dir).glob("*.gguf"))
    except Exception:
        return False


def find_template(arch, dirs, prefer_weights=False, meta=None):
    """按架构+几何找最佳模板包；几何匹配优先，其次带投机器，再纯程序包。"""
    cands = [t for t in list_templates(dirs) if t["arch"] == arch]
    if not cands:
        return None, []
    importable = [c for c in cands if c["has_tokenizer"] and (c["has_weights"] or not prefer_weights)]
    pool = importable if importable else cands
    m = meta or {}

    def score(c):
        g = _tpl_geom(c["path"])
        s = 0
        if g.get("hidden") and m.get("hidden") and int(g["hidden"]) == int(m["hidden"]):
            s += 8
        if g.get("layers") and m.get("layers") and int(g["layers"]) == int(m["layers"]):
            s += 4
        if g.get("vocab") and m.get("vocab") and int(g["vocab"]) == int(m["vocab"]):
            s += 4
        if g.get("kv_heads") and m.get("kv_heads") and int(g["kv_heads"]) == int(m["kv_heads"]):
            s += 2
        if _tpl_has_drafter(c["path"]):
            s += 3
        if prefer_weights and c["has_weights"]:
            s += 2
        return s

    pool = sorted(pool, key=lambda c: (-score(c), c["path"]))
    return pool[0], cands


# ---------------------------------------------------------------- 包生成


def _copy_file_retry(src, dst, tries=6):
    last = None
    for i in range(tries):
        try:
            shutil.copy2(src, dst)
            return True
        except (PermissionError, OSError) as e:
            last = e
            time.sleep(0.25 * (i + 1))
    raise last


def _copy_program(src_dir, dst_dir):
    dst_dir.mkdir(parents=True, exist_ok=True)
    for f in Path(src_dir).rglob("*"):
        rel = f.relative_to(src_dir)
        if f.is_dir():
            (dst_dir / rel).mkdir(parents=True, exist_ok=True)
        else:
            (dst_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            _copy_file_retry(f, dst_dir / rel)

def _slugify(name):
    s = re.sub(r"[^\w.\-]+", "-", str(name)).strip("-")
    return s or "model"


def find_template_by_path(tpl_path, dirs):
    """在模板列表中按绝对路径匹配（校验其为可用模板包）。"""
    try:
        want = str(Path(tpl_path).resolve()).lower()
    except Exception:
        return None
    for t in list_templates(dirs):
        try:
            if str(Path(t["path"]).resolve()).lower() == want:
                return t
        except Exception:
            continue
    # 兜底：直接校验目录本身
    p = Path(tpl_path)
    if (p / "program").is_dir() and (p / "llm_config.json").is_file() and (p / "model.json").is_file():
        return {
            "path": str(p),
            "prefix": "",
            "arch": json.loads((p / "llm_config.json").read_text("utf-8")).get("arch") or "",
            "name": p.name,
            "programs": len(list((p / "program").glob("*.loom"))),
            "has_weights": False,
            "has_head_weights": (p / "head_weights.loom").is_file(),
            "has_tokenizer": (p / "tokenizer.json").is_file(),
            "has_mtp_mmproj": False,
            "has_mmproj": False,
        }
    return None



def _gen_ctx_default():
    """生成包时的上下文容量（可在设置页配置 gen_context）。"""
    for cand in ("config.json",):
        try:
            with open(cand, encoding="utf-8") as f:
                import json as _j
                cfg = _j.load(f)
            v = int(cfg.get("gen_context") or 0)
            if v > 0:
                return v
        except Exception:
            pass
    return 32768


# loom-serve 对文本服务 preset 的硬上限（超出会报
# "llm requires pooled epochs without MTP, at most 128 shapes and a context of at most 262144"）
LLM_MAX_CONTEXT = 262144


def _clamp_ctx(ctx):
    try:
        v = int(ctx or 0)
    except Exception:
        v = 0
    if v <= 0:
        v = 32768
    return min(v, LLM_MAX_CONTEXT)


def _services_and_presets(tpl_mj, has_vision, has_spec=True, gen_ctx=None, model_ctx=None):
    """构造与官方包一致的顶层 services 注册表与 presets（loom-serve 必填）。"""
    ctx = _clamp_ctx(gen_ctx or _gen_ctx_default())
    if model_ctx:
        try:
            ctx = min(ctx, _clamp_ctx(model_ctx))
        except Exception:
            pass
    comps = {"image": {"version": 1}} if has_vision else None
    svc = {"kind": "text", "version": 1}
    if comps:
        svc["components"] = comps
    execu = {
        # 单会话串行：多会话并发（尤其两个长上下文的 prefill 同时跑）会触发 AMD 驱动
        # DATA_LOSS(15) 队列重置，串行化后引擎排队执行，稳定。
        "rows": 1,
        "context_capacity": ctx,
        "prefill_capacity": 2048,
        "max_tokens": 4096,
        "draft_depth": 0,
    }
    try:
        tpl_exec = (((tpl_mj or {}).get("presets") or {}).get("chat") or {}).get("execution") or {}
        if isinstance(tpl_exec, dict) and tpl_exec:
            # rows / prefill_capacity 固定为安全值，不继承模板（模板常为 4 / 4096）
            keys = ("max_tokens",)
            execu.update({k: v for k, v in tpl_exec.items() if k in keys})
    except Exception:
        pass
    presets = {
        "chat": {
            "service": "chat",
            "variant": "gguf",
            "programs": "source",
            "execution": execu,
        }
    }
    return {"chat": svc}, presets


# ---------------------------------------------------------------- 模板自动下载
LOOM_HF = "https://huggingface.co"
import threading
GGUF_GEN_LOCK = threading.Lock()


def _http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "LoomConsole/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _http_json(url, timeout=20):
    return json.loads(_http_get(url, timeout).decode("utf-8", "replace"))


def _hf_loom_repos(limit=100):
    """列出 loom-fun 组织下的 -loom 仓库（分页扫描）。"""
    out = []
    for page in range(0, 5):
        try:
            data = _http_json("%s/api/models?author=loom-fun&limit=%d" % (LOOM_HF, limit))
        except Exception:
            break
        if not isinstance(data, list) or not data:
            break
        for x in data:
            rid = x.get("id") or ""
            if rid.startswith("loom-fun/") and rid.endswith("-loom"):
                out.append(rid)
        if len(data) < limit:
            break
    return out


def fetch_template(arch, store_root, log=None):
    """从 loom-fun 下载与 arch 匹配的 Loom 模板包（程序 + 配置 + 词表）。"""
    try:
        repos = _hf_loom_repos()
    except Exception as e:
        if log:
            log("模板仓库列表获取失败: %s" % e)
        return None
    cands = [r for r in repos if "VL" not in r.split("/")[-1]]
    # 优先名称里带 Instruct / 常规版本的
    cands.sort(key=lambda r: (0 if re.search(r"instruct|2507", r, re.I) else 1, len(r), r))
    if log:
        log("扫描 %d 个 loom-fun 模板仓库，匹配 arch=%s …" % (len(cands), arch))
    for rid in cands:
        name = rid.split("/")[-1]
        try:
            cfg = _http_json("%s/%s/resolve/main/llm_config.json" % (LOOM_HF, rid))
        except Exception:
            continue
        if (cfg or {}).get("arch") != arch:
            continue
        dest = Path(store_root) / name
        try:
            dest.mkdir(parents=True, exist_ok=True)
            files = _http_json("%s/api/models/%s" % (LOOM_HF, rid)).get("siblings") or []
            names = [f.get("rfilename") for f in files if f.get("rfilename")]
            want = [n for n in names
                    if n in ("model.json", "llm_config.json", "weights.loom", "head_weights.loom",
                             "tokenizer.json", "info.json", "config.json")
                    or n.startswith("program/")]
            if log:
                log("下载模板 %s（%d 个文件）…" % (rid, len(want)))
            for n in want:
                target = dest / n
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    target.write_bytes(_http_get("%s/%s/resolve/main/%s" % (LOOM_HF, rid, n)))
                except Exception:
                    pass
            if (dest / "program").is_dir() and (dest / "llm_config.json").is_file():
                if log:
                    log("模板已就绪: %s" % dest)
                return str(dest)
        except Exception as e:
            if log:
                log("下载模板 %s 失败: %s" % (rid, e))
            continue
    return None


def generate(gguf_path, out_root, tpl_dirs, name=None, display=None, template=None, templates_root=None, log=None, mmproj_path=None, force=False):
    with GGUF_GEN_LOCK:
        return _generate_locked(gguf_path, out_root, tpl_dirs, name, display, template, templates_root, log, mmproj_path=mmproj_path, force=force)


def _generate_locked(gguf_path, out_root, tpl_dirs, name=None, display=None, template=None, templates_root=None, log=None, mmproj_path=None, force=False):
    """从 GGUF 生成 Loom 模型包。返回 {ok, dir, meta, template, warnings, ...}"""
    gguf_path = Path(gguf_path)
    if not gguf_path.is_file() or gguf_path.suffix.lower() != ".gguf":
        return {"ok": False, "error": "不是 .gguf 文件: %s" % gguf_path}
    try:
        meta = gguf_meta(gguf_path)
    except Exception as e:
        return {"ok": False, "error": "GGUF 解析失败: %s" % e}
    if not meta.get("arch"):
        return {"ok": False, "error": "GGUF 缺少 general.architecture，无法确定架构"}
    if not meta.get("is_main"):
        return {"ok": False, "error": "这是辅助 GGUF（MTP 头或视觉投影器），请选择主模型文件", "meta": meta}
    if template:
        tpl = find_template_by_path(template, tpl_dirs)
        cands = list_templates(tpl_dirs)
        if not tpl:
            return {"ok": False, "error": "指定模板不可用: %s" % template}
    else:
        tpl, cands = find_template(meta["arch"], tpl_dirs, meta=meta)
    if not tpl:
        # 本地无模板：尝试从 loom-fun 自动下载同架构模板
        root = Path(templates_root) if templates_root else Path(out_root).parent / "templates"
        got = fetch_template(meta["arch"], root, log=log)
        if got:
            tpl = find_template_by_path(got, [str(root)] + list(tpl_dirs or []))
            if tpl:
                cands = list_templates(list(tpl_dirs or []) + [str(root)])
        if not tpl:
            return {
                "ok": False,
                "error": "本地没有 arch=%s 的 Loom 模板包，且自动下载失败（网络不可用或 loom-fun 无该架构）；可手动放置模板或走 loom-port-llm 工作流" % meta["arch"],
                "arch": meta["arch"],
                "candidates": cands,
                "need": "loom-skills",
                "meta": meta,
            }
    tpl_path = Path(tpl["path"])
    slug = _slugify(name or Path(meta["name"] or gguf_path.stem).name)
    outdir = Path(out_root) / slug
    warnings = []
    upgraded = False
    regen_same = False
    final_outdir = None

    def _same_source(d):
        try:
            info = json.loads((d / "loomgen.json").read_text("utf-8"))
            if str(info.get("source") or "") == str(gguf_path):
                return True
            return info.get("meta", {}).get("name") == gguf_path.name
        except Exception:
            return False

    def _pkg_main_gguf(d):
        """包内主权重（排除 mtp/mmproj/draft）。"""
        try:
            cands = []
            for f in (Path(d) / "parameter").glob("*.gguf"):
                n = f.name.lower()
                if n.startswith(("mtp-", "nextn-")) or "mmproj" in n or "dflash" in n or "draft" in n:
                    continue
                cands.append(f)
            return max(cands, key=lambda f: f.stat().st_size) if cands else None
        except Exception:
            return None

    def _same_weights(d, g):
        """已有包的主权重与本次源文件是否同一份（同 inode 或同名同大小）。"""
        try:
            have = _pkg_main_gguf(d)
            if have is None:
                return False
            if os.path.exists(have) and os.path.exists(g):
                if os.path.samefile(have, g):
                    return True
            return have.name.lower() == Path(g).name.lower() and have.stat().st_size == Path(g).stat().st_size
        except Exception:
            return False

    if outdir.exists():
        if not (outdir / "program").is_dir():
            if _same_weights(outdir, gguf_path):
                upgraded = True
                warnings.append("目标包已存在（导入包），已原地升级为算子包")
            else:
                warnings.append("同名目录里的权重与本次源文件不同：另建新包，避免覆盖")
                for alt in [Path(out_root) / ("%s-loom%d" % (slug, i)) for i in range(2, 30)]:
                    if not alt.exists():
                        outdir = alt
                        break
                else:
                    return {"ok": False, "error": "同名输出目录过多，请手动填写包名: %s" % outdir}
        elif _same_source(outdir) and _same_weights(outdir, gguf_path):
            upgraded = True
            warnings.append("目标包已存在且同源：已重新生成（覆盖）")
            regen_same = True
        else:
            hit = None
            for alt in [Path(out_root) / ("%s-loom%d" % (slug, i)) for i in range(2, 20)]:
                if alt.exists() and _same_source(alt) and _same_weights(alt, gguf_path) and (alt / "program").is_dir():
                    hit = alt
                    break
            if hit is not None:
                outdir = hit
                upgraded = True
                regen_same = True
                warnings.append("目标包已存在且同源：已重新生成（覆盖）")
            else:
                for alt in [Path(out_root) / ("%s-loom%d" % (slug, i)) for i in range(2, 20)]:
                    if not alt.exists():
                        outdir = alt
                        break
                else:
                    return {"ok": False, "error": "同名输出目录过多，请手动填写包名: %s" % outdir}
    if (outdir / "program").is_dir() and not upgraded:
        return {"ok": False, "error": "输出目录已存在: %s" % outdir}
    if regen_same:
        final_outdir = outdir
        outdir = outdir.with_name(outdir.name + ".__new")
        shutil.rmtree(outdir, ignore_errors=True)
    _preexisting = outdir.exists()
    outdir.mkdir(parents=True, exist_ok=True)
    param = outdir / "parameter"
    param.mkdir(exist_ok=True)
    param = outdir / "parameter"
    param.mkdir(exist_ok=True)

    # 1) 程序与数据文件（逐文件复制 + 重试：Defender 实时扫描可能短暂占用新写入文件）
    _copy_program(tpl_path / "program", outdir / "program")
    for fname in ("weights.loom", "head_weights.loom"):
        src = tpl_path / fname
        if src.is_file():
            shutil.copy2(src, outdir / fname)
        else:
            warnings.append("模板缺少 %s" % fname)
    tok = tpl_path / "tokenizer.json"
    if tok.is_file():
        shutil.copy2(tok, outdir / "tokenizer.json")
    else:
        warnings.append("模板缺少 tokenizer.json（需从基座仓库下载同名文件）")

    # 2) 权重：同盘硬链接（零拷贝），失败则提示
    dst_gguf = param / gguf_path.name
    if dst_gguf.is_file() and dst_gguf.stat().st_size == gguf_path.stat().st_size:
        pass  # 原地升级：权重已在位
    else:
        try:
            os.link(str(gguf_path), str(dst_gguf))
        except OSError as e:
            warnings.append("硬链接失败（%s），请手动复制 GGUF 到 %s" % (e, dst_gguf))
            dst_gguf = None
    if dst_gguf is None and (param / gguf_path.name).is_file():
        dst_gguf = param / gguf_path.name
    # 3) 视觉投影器 / MTP 侧车文件（同目录自动发现；也支持显式指定）
    vision = []
    mtp = []
    if mmproj_path:
        mp = Path(mmproj_path)
        if mp.is_file():
            dst = param / mp.name
            if not dst.exists():
                try:
                    os.link(str(mp), str(dst))
                except OSError:
                    shutil.copy2(mp, dst)
            vision.append(mp.name)
    for f in sorted(gguf_path.parent.glob("*.gguf")):
        n = f.name.lower()
        if n.startswith("mmproj") or "mmproj" in n:
            try:
                os.link(str(f), str(param / f.name))
                vision.append(f.name)
            except OSError as e:
                if (param / f.name).exists() and (param / f.name).stat().st_size == f.stat().st_size:
                    vision.append(f.name)   # 已存在同大小文件：视为已链接
                else:
                    warnings.append("mmproj 硬链接失败(%r): %s" % (e, f.name))
        elif n.startswith("mtp-") or n.startswith("nextn-"):
            try:
                os.link(str(f), str(param / f.name))
                mtp.append(f.name)
            except OSError as e:
                if (param / f.name).exists() and (param / f.name).stat().st_size == f.stat().st_size:
                    mtp.append(f.name)
                else:
                    warnings.append("MTP 头硬链接失败(%r): %s" % (e, f.name))

    # 4) llm_config.json：模板几何 → 目标 GGUF 几何
    tpl_cfg = json.loads((tpl_path / "llm_config.json").read_text("utf-8"))
    _tpl_quant = ""
    try:
        _m = re.search(r"(Q\d[_A-Z0-9]+|IQ\d[_A-Z0-9]*|BF16|F16)", str(tpl_cfg.get("gguf") or ""), re.I)
        _tpl_quant = _m.group(1) if _m else ""
    except Exception:
        _tpl_quant = ""
    cfg = dict(tpl_cfg)
    cfg.update(
        {
            "name": display or meta.get("name") or slug,
            "arch": meta["arch"],
            "gguf": dst_gguf.name if dst_gguf else gguf_path.name,
            "hidden": meta.get("hidden") or tpl_cfg.get("hidden"),
            "layers": meta.get("layers") or tpl_cfg.get("layers"),
            "heads": meta.get("heads") or tpl_cfg.get("heads"),
            "kv_heads": meta.get("kv_heads") or tpl_cfg.get("kv_heads"),
            "head_dim": meta.get("head_dim") or tpl_cfg.get("head_dim"),
            "ffn": meta.get("ffn") or tpl_cfg.get("ffn"),
            "vocab": meta.get("vocab") or tpl_cfg.get("vocab"),
            "context_length": meta.get("context") or tpl_cfg.get("context_length"),
            "rms_eps": meta.get("rms_eps") or tpl_cfg.get("rms_eps"),
            "rope_theta": meta.get("rope_theta") or tpl_cfg.get("rope_theta"),
            "eos_id": meta.get("eos") if meta.get("eos") is not None else tpl_cfg.get("eos_id"),
            "bos_id": meta.get("bos") if meta.get("bos") is not None else tpl_cfg.get("bos_id"),
            "tied_embeddings": bool(meta.get("tied_embeddings")),
            "model_id": display or slug,
        }
    )
    if isinstance(cfg.get("arch_meta"), dict):
        am = cfg["arch_meta"]
        for fld, src in (("block_count", "layers"), ("embedding_length", "hidden"), ("context_length", "context")):
            if meta.get(src):
                am[fld] = meta[src]
    # 4a) 投机头：优先独立 MTP 文件（与官方包形态一致），否则禁用。
    #     先按量化筛选：Q4_K_M 之类的 K-quant MTP 头与模板的 f16 几何不匹配，注册必失败。
    if mtp:
        good = []
        for name in mtp:
            ok, why = _mtp_acceptable(param / name)
            if ok:
                good.append(name)
            else:
                warnings.append("忽略 MTP 头 %s：%s" % (name, why))
        if good:
            mtp = good[:1]
        else:
            warnings.append("所有 MTP 头都与模板不兼容：投机解码已禁用")
            mtp = []
    mtp_cfg = cfg.get("mtp")
    if mtp:
        if isinstance(mtp_cfg, dict):
            mtp_cfg["gguf"] = mtp[0]
            mtp_cfg.pop("gguf_device", None)
            mtp_layers = mtp_cfg.get("layers")
            if not mtp_layers and meta.get("layers"):
                mtp_cfg["layers"] = [int(meta["layers"])]
        else:
            cfg["mtp"] = {"layers": [int(meta.get("layers") or 0)], "gguf": mtp[0]}
    else:
        cfg.pop("mtp", None)
        warnings.append("未发现独立 MTP 头文件：投机解码已禁用（若 GGUF 内置 blk.%d 头，Loom 程序不会加载它）" % (int(meta.get("layers") or 0)))
    # 4b) 视觉投影器
    if vision:
        vis_cfg = cfg.get("vision")
        if isinstance(vis_cfg, dict):
            vis_cfg["mmproj"] = vision[0]
        else:
            cfg["vision"] = {"mmproj": vision[0], "family": "qwen3vl_merger"}
    else:
        cfg.pop("vision", None)
    # 4c) dflash/drafter 侧车缺失时移除（模板可能引用本地没有的投机器 GGUF，
    #     否则引擎会报 unknown parameter scope 'draft'）
    # 4d) 模板的生成器元数据（reference/resolved 含 facet/drafted 等），
    #     card 会按这些 scope 校验参数；生成包必须移除
    cfg.pop("reference", None)
    cfg.pop("resolved", None)
    # 4e) dflash 投机器：模板程序（prepare.loom）硬性要求 parameter scope "draft"，
    #     所以能找到投机器 GGUF 时必须一起打包，找不到则移除 draft 配置
    draft_files = []
    draft_cfg = cfg.get("draft")
    if isinstance(draft_cfg, dict) and draft_cfg.get("gguf"):
        name = Path(draft_cfg["gguf"]).name
        cands = [Path(gguf_path.parent) / name, tpl_path / name]
        for alt in (gguf_path.parent, tpl_path):
            for f in alt.glob("*.gguf"):
                if "dflash" in f.name.lower() and f.name not in [c.name for c in cands]:
                    cands.append(f)
        src = next((c for c in cands if c.is_file()), None)
        if src:
            dst = param / name
            if not dst.exists():
                try:
                    os.link(str(src), str(dst))
                except OSError:
                    shutil.copy2(src, dst)
            draft_files.append(name)
        else:
            cfg.pop("draft", None)
            warnings.append("模板要求 dflash 投机器 %s，但本地未找到：已移除 draft 配置（无投机解码）" % name)
    cfg.pop("drafter", None)
    (outdir / "llm_config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")

    # 4f) 模板量化 vs 当前 GGUF 量化：不一致时加载可能被权重策略拒绝
    try:
        mq = re.search(r"((?:I?Q\d+[_A-Z0-9]*(?:_[A-Z0-9]+)*)|BF16|F16)", Path(gguf_path).name, re.I)
        my_q = mq.group(1) if mq else str(meta.get("quant") or "")
        if _tpl_quant and my_q and _tpl_quant.lower() != my_q.lower():
            _msg = ("量化不匹配：模板「%s」的权重策略按 %s 生成，当前 GGUF 是 %s。"
                    "实测这种包会注册失败（权重尺寸不符）或能加载但输出乱码。"
                    "请改用与模板同量化的权重（Qwen3.5-4B 官方 Q4_K_M），或勾选「允许量化不匹配」强制生成。"
                    % (tpl.get("name") or Path(tpl["path"]).name, _tpl_quant, my_q))
            if not force:
                if not _preexisting:
                    shutil.rmtree(outdir, ignore_errors=True)   # 不留半成品空包
                return {
                    "ok": False,
                    "error": _msg,
                    "can_force": True,
                    "quant_mismatch": {"template": _tpl_quant, "gguf": my_q},
                    "template": {"name": tpl.get("name"), "path": str(tpl_path)},
                    "meta": meta,
                }
            warnings.append(_msg)
    except Exception:
        pass

    # 5) model.json：程序入口沿用模板，参数指向新权重
    tpl_mj = json.loads((tpl_path / "model.json").read_text("utf-8"))
    model_files = []
    if dst_gguf:
        model_files.append({"path": "parameter/" + dst_gguf.name, "format": "gguf"})
    for m in mtp:
        model_files.append({"path": "parameter/" + m, "format": "gguf"})
    vision_files = [{"path": "parameter/" + v, "format": "gguf"} for v in vision]
    chat = {
        "programs": ["source"],
        "config": dict((tpl_mj.get("variants", {}).get("gguf", {}).get("services", {}).get("chat", {}) or {}).get("config") or {"llm.card": True}),
        "parameters": {"model": {"files": model_files}},
        "tokenizers": {"text": "tokenizer.json"},
    }
    if vision_files:
        chat["parameters"]["vision"] = {"files": vision_files}
    if draft_files:
        chat["parameters"]["draft"] = {"files": [{"path": "parameter/" + d, "format": "gguf"} for d in draft_files]}
    has_spec = bool(mtp) or bool(draft_files)
    top_services, presets = _services_and_presets(
        tpl_mj, bool(vision_files), has_spec, gen_ctx=meta.get("context"))
    mj = {
        "schema_version": 1,
        "model": {"id": display or slug, "name": display or meta.get("name") or slug},
        "programs": {"source": tpl_mj.get("programs", {}).get("source") or tpl_mj.get("programs", {}).get("source_snapshot") or {}},
        "services": top_services,
        "variants": {"gguf": {"services": {"chat": chat}}},
        "presets": presets,
        "origins": {
            "checkpoint": {"kind": "local", "path": str(gguf_path), "arch": meta["arch"], "quant": meta.get("quant")},
            "template": {"package": str(tpl_path), "name": tpl.get("name")},
        },
    }
    (outdir / "model.json").write_text(json.dumps(mj, ensure_ascii=False, indent=2), "utf-8")
    if final_outdir is not None:
        old_dir = final_outdir.with_name(final_outdir.name + ".__old")
        shutil.rmtree(old_dir, ignore_errors=True)
        try:
            os.rename(str(final_outdir), str(old_dir))
        except OSError:
            old_dir = None
        try:
            os.rename(str(outdir), str(final_outdir))
            outdir = final_outdir
        except OSError:
            pass
        if old_dir:
            shutil.rmtree(old_dir, ignore_errors=True)
    # 6) 元数据快照（GUI 用，非 Loom 必需）
    info = {
        "schema_version": 1,
        "generated_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
        "source": str(gguf_path),
        "meta": meta,
        "template": tpl,
        "vision": vision,
        "mtp": mtp,
        "warnings": warnings,
        "packages": {},
    }
    (outdir / "loomgen.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), "utf-8")
    return {
        "ok": True,
        "dir": str(outdir),
        "slug": slug,
        "arch": meta["arch"],
        "meta": meta,
        "template": tpl,
        "warnings": warnings,
        "vision": vision,
        "mtp": mtp,
    }


# ---------------------------------------------------------------- 检查 / 导入
def inspect_gguf(gguf_path, dirs):
    """检查 GGUF 是否可生成 Loom 包：元数据 + 模板候选 + 阻塞原因。"""
    gguf_path = Path(gguf_path)
    if not gguf_path.is_file() or gguf_path.suffix.lower() != ".gguf":
        return {"ok": False, "error": "不是 .gguf 文件: %s" % gguf_path}
    try:
        meta = gguf_meta(gguf_path)
    except Exception as e:
        return {"ok": False, "error": "GGUF 解析失败: %s" % e}
    out = {"ok": True, "meta": meta, "templates": [], "template": None, "can_generate": True, "reason": ""}
    if not meta.get("is_main"):
        out["can_generate"] = False
        out["reason"] = "这是辅助 GGUF（MTP 头/mmproj），不能直接生成主模型包"
        return out
    tpl, cands = find_template(meta.get("arch") or "", dirs)
    out["templates"] = cands
    out["template"] = tpl
    if not tpl:
        out["can_generate"] = False
        out["reason"] = "本地没有 arch=%s 的 Loom 模板包（需先下载同架构的 loom-fun 包，或走 loom-skills 移植流程）" % (meta.get("arch") or "?")
    return out


def import_model(gguf_path, out_root, name=None, display=None):
    """导入本地 GGUF：建包目录 + 硬链接权重 + 最小 model.json（无算子），随后可一键生成。"""
    gguf_path = Path(gguf_path)
    if not gguf_path.is_file() or gguf_path.suffix.lower() != ".gguf":
        return {"ok": False, "error": "不是 .gguf 文件: %s" % gguf_path}
    try:
        meta = gguf_meta(gguf_path)
    except Exception as e:
        return {"ok": False, "error": "GGUF 解析失败: %s" % e}
    if not meta.get("is_main"):
        return {"ok": False, "error": "这是辅助 GGUF（MTP 头或视觉投影器），请选择主模型文件"}
    slug = _slugify(name or Path(meta.get("name") or gguf_path.stem).name)
    outdir = Path(out_root) / slug
    warnings = []
    if outdir.exists():
        # 已有同名包：导入包（无 program/）允许原地补链；算子包则换名，避免覆盖
        if not (outdir / "program").is_dir():
            warnings.append("已存在同名导入包，原地补链更新")
        else:
            n = 2
            while True:
                cand = Path(out_root) / ("%s-import%d" % (slug, n))
                if not cand.exists():
                    outdir = cand
                    warnings.append("同名包已存在，改用 %s" % cand.name)
                    break
                n += 1
    outdir.mkdir(parents=True, exist_ok=True)
    param = outdir / "parameter"
    param.mkdir(parents=True, exist_ok=True)
    files = []
    dst = param / gguf_path.name
    try:
        if dst.exists():
            # 重复导入同一文件：沿用已有硬链接，不报错
            files.append({"path": "parameter/" + dst.name, "format": "gguf"})
        else:
            os.link(str(gguf_path), str(dst))
            files.append({"path": "parameter/" + dst.name, "format": "gguf"})
    except OSError as e:
        warnings.append("硬链接失败（%r），请手动复制 %s" % (e, gguf_path))
    vision = []
    mtp = []
    for f in sorted(gguf_path.parent.glob("*.gguf")):
        b = f.name.lower()
        if b == gguf_path.name.lower():
            continue
        if b.startswith("mmproj") or "mmproj" in b:
            try:
                if not (param / f.name).exists():
                    os.link(str(f), str(param / f.name))
                vision.append({"path": "parameter/" + f.name, "format": "gguf"})
            except OSError as e:
                warnings.append("mmproj 硬链接失败（%r）" % e)
        elif b.startswith("mtp-") or b.startswith("nextn-"):
            try:
                if not (param / f.name).exists():
                    os.link(str(f), str(param / f.name))
                mtp.append({"path": "parameter/" + f.name, "format": "gguf"})
            except OSError as e:
                warnings.append("MTP 头硬链接失败（%r）" % e)
    mj = {
        "schema_version": 1,
        "model": {"id": display or meta.get("name") or slug, "name": display or meta.get("name") or slug},
        "programs": {},
        "services": {"chat": {"kind": "text", "version": 1}} if not vision else {"chat": {"kind": "text", "version": 1, "components": {"image": {"version": 1}}}},
        "presets": _services_and_presets(None, bool(vision))[1],
        "variants": {
            "gguf": {
                "services": {
                    "chat": {
                        "programs": [],
                        "config": {"llm.card": True},
                        "parameters": {"model": {"files": files + mtp}},
                        "tokenizers": {"text": ""},
                    }
                }
            }
        },
        "origins": {
            "checkpoint": {"kind": "local", "path": str(gguf_path), "arch": meta.get("arch"), "quant": meta.get("quant")}
        },
    }
    if vision:
        mj["variants"]["gguf"]["services"]["chat"]["parameters"]["vision"] = {"files": vision}
    (outdir / "model.json").write_text(json.dumps(mj, ensure_ascii=False, indent=2), "utf-8")
    info = {
        "schema_version": 1,
        "imported_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
        "meta": meta,
        "warnings": warnings,
        "status": "imported",
    }
    if re.search(r"embed", str(meta.get("name") or "") + " " + meta.get("arch") or "", re.I):
        warnings.append("该 GGUF 是嵌入模型：生成的 chat 包只用于验证算子，真正的嵌入服务需要 embedding 程序（Loom 暂无现成模板）")
    (outdir / "loomgen.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), "utf-8")
    return {"ok": True, "dir": str(outdir), "slug": slug, "meta": meta, "warnings": warnings, "vision": vision, "mtp": mtp}


# ---------------------------------------------------------------- 仓库检索
def _http_json(url, data=None, headers=None, timeout=12):
    hdrs = {"User-Agent": "LoomConsole/1.0"}
    hdrs.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ms_detail(repo, token=None, timeout=10):
    """魔塔仓库详情（匿名可读）。返回 Data 或 None。"""
    try:
        d = _http_json("https://modelscope.cn/api/v1/models/%s" % repo,
                       headers={"Authorization": token} if token else None, timeout=timeout)
        return d.get("Data") if d.get("Code") == 200 else None
    except Exception:
        return None


def _ms_search_api(query, token=None, timeout=12):
    """魔塔官方搜索（需登录）。成功返回 rows，失败返回 None。"""
    try:
        d = _http_json("https://modelscope.cn/api/v1/models",
                       data={"Search": query, "PageSize": 16, "PageNumber": 1},
                       headers={"Authorization": token} if token else None, timeout=timeout)
    except Exception:
        return None
    if not d.get("Success") and d.get("Code") != 200:
        return None
    rows = []
    for x in (d.get("Data") or {}).get("Models") or (d.get("Data") or {}).get("Model") or []:
        pid = x.get("Path") or ((x.get("NameSpace") or x.get("Namespace") or "") + "/" + (x.get("Name") or ""))
        rows.append({"id": pid, "name": x.get("Name") or "", "downloads": x.get("Downloads"),
                     "likes": x.get("Stars"), "updated": x.get("UpdatedTime"), "on_ms": True})
    return rows or None


def search_repo(source, query, token=None, timeout=12):
    """仓库检索。
    - modelscope：优先官方搜索（需 token）；无 token 时用 HF 检索结果逐个核对魔塔是否存在，
      只保留魔塔上真实存在的仓库（on_ms=True）。
    - hf：HuggingFace 原生检索。
    - query 直接是 owner/name 时跳过检索，验证后返回单条。
    """
    src = _norm_source(source)
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "source": src, "error": "缺少查询词", "data": []}
    try:
        if "/" in q and " " not in q:
            if src == "modelscope":
                det = _ms_detail(q, token)
                if not det:
                    return {"ok": False, "source": src, "error": "魔塔上没有该仓库: %s" % q, "data": []}
                return {"ok": True, "source": src, "exact": True, "data": [{
                    "id": q, "name": q.split("/")[-1], "downloads": det.get("Downloads"),
                    "likes": det.get("Stars"), "updated": det.get("LastUpdatedTime"), "on_ms": True}]}
            return {"ok": True, "source": src, "exact": True, "data": [{
                "id": q, "name": q.split("/")[-1], "on_ms": None}]}

        if src == "modelscope":
            rows = _ms_search_api(q, token)
            if rows:
                return {"ok": True, "source": src, "data": rows[:16]}
            # 退路：HF 检索 + 魔塔存在性核对（并发）
            hf = search_repo("hf", q)
            _all = hf.get("data") or []
            _gguf = [c for c in _all if "gguf" in (c.get("tags") or []) or str(c.get("id", "")).lower().endswith("-gguf")]
            cands = (_gguf or _all)[:12]
            out = []
            with ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(_ms_detail, c["id"], token): c for c in cands}
                for f, c in futs.items():
                    try:
                        if f.result():
                            c["on_ms"] = True
                            out.append(c)
                    except Exception:
                        pass
            if out:
                return {"ok": True, "source": src, "note": "魔塔搜索接口需登录，已用 HF 检索并逐个核对魔塔存在性", "data": out}
            return {"ok": False, "source": src,
                    "error": "魔塔搜索接口需登录（可填写魔塔 Token 后重试），且 HF 检索结果在魔塔上均不存在",
                    "data": []}

        url = "https://huggingface.co/api/models?search=%s&limit=16" % urllib.parse.quote(q)
        data = _http_json(url, timeout=timeout)
        rows = []
        for x in data if isinstance(data, list) else []:
            rows.append({"id": x.get("id"), "name": (x.get("id") or "").split("/")[-1],
                         "downloads": x.get("downloads"), "likes": x.get("likes"),
                         "updated": x.get("lastModified"), "tags": (x.get("tags") or [])[:6], "on_ms": None})
        return {"ok": True, "source": src, "data": rows}
    except Exception as e:
        return {"ok": False, "source": src, "error": "仓库检索失败（网络/代理）: %s" % e, "data": []}


# ---------------------------------------------------------------- CLI
def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "info" and len(argv) >= 3:
        print(json.dumps(gguf_meta(argv[2]), ensure_ascii=False, indent=2))
    elif cmd == "find" and len(argv) >= 4:
        print(json.dumps(list_templates(argv[3:]), ensure_ascii=False, indent=2))
    elif cmd == "gen" and len(argv) >= 4:
        print(json.dumps(generate(argv[2], argv[3], argv[4:] if len(argv) > 4 else ["."]), ensure_ascii=False, indent=2))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv))


urlquote = urllib.parse.quote

def list_repo_files(source, repo, timeout=15):
    """列出仓库中的文件（大小、路径），供下载对话框选择。"""
    repo = str(repo or "").strip()
    if not repo:
        return {"ok": False, "error": "缺少仓库名"}
    try:
        if _norm_source(source) == "modelscope":
            url = "https://modelscope.cn/api/v1/models/%s/repo/files?Revision=master&Recursive=true" % urlquote(repo)
            req = urllib.request.Request(url, headers={"User-Agent": "LoomConsole/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            files = ((data.get("Data") or {}).get("Files")) or []
            rows = [{"path": f.get("Path"), "size": f.get("Size")} for f in files
                    if f.get("Path")]
        else:
            url = "https://huggingface.co/api/models/%s?blobs=true" % repo
            req = urllib.request.Request(url, headers={"User-Agent": "LoomConsole/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            sib = data.get("siblings") or []
            rows = [{"path": x.get("rfilename"), "size": x.get("size")} for x in sib
                    if x.get("rfilename")]
        rows.sort(key=lambda x: (not str(x.get("path") or "").lower().endswith(".gguf"),
                                 str(x.get("path") or "").lower()))
        return {"ok": True, "source": source or "hf", "repo": repo, "data": rows}
    except Exception as e:
        return {"ok": False, "error": "仓库文件列表获取失败（网络/代理）: %s" % e, "data": []}



def _norm_source(source):
    """把 'ms' / 'modelscope' / 'model_scope' / '魔塔' 归一为 'modelscope'，其余视为 'hf'。"""
    v = str(source or "hf").strip().lower()
    if v in ("ms", "modelscope", "model_scope", "modlescope", "魔塔"):
        return "modelscope"
    return "hf"


def _dl_url(source, repo, relpath):
    """下载地址。

    魔塔优先用官方直链 /models/<repo>/resolve/master/<file>（浏览器同款，CDN 直出、
    单连接实测 20-28 MB/s）；旧版 api/v1/...repo?FilePath= 作为回退。
    """
    if _norm_source(source) == "modelscope":
        return "https://modelscope.cn/models/%s/resolve/master/%s" % (repo, urlquote(relpath))
    return ("https://huggingface.co/%s/resolve/main/%s?download=true" % (repo, urlquote(relpath)))


def _dl_url_alt(source, repo, relpath):
    """回退地址（魔塔旧 API 形式）。"""
    if _norm_source(source) == "modelscope":
        return ("https://modelscope.cn/api/v1/models/%s/repo?Revision=master&FilePath=%s"
                % (urlquote(repo), urlquote(relpath)))
    return None


def _dl_probe(url, timeout=20):
    """返回 (总字节, 是否支持 Range)。"""
    req = urllib.request.Request(url, headers={"User-Agent": "LoomConsole/1.0", "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        cr = r.headers.get("Content-Range") or ""
        if r.status == 206 and "/" in cr:
            try:
                return int(cr.rsplit("/", 1)[1]), True
            except Exception:
                pass
        return int(r.headers.get("Content-Length") or 0), False


def download_file(source, repo, relpath, dest, progress=None, timeout=25, segments=None):
    """下载单个文件（分片并发 + 断点续传 + 停滞重试）。

    - 先探测总大小与 Range 支持；支持则按 segments 片并发拉取，写入同一 .part 文件。
    - 断点信息写在 <tmp>.json，中断后重下同一文件可从已完成进度继续。
    - 默认单连接（实测 HF/魔塔多连接并发会被压到 0 字节）；需要时用 segments 显式开分片。
    - 单连接读超时 = timeout 秒，超时视为停滞，从当前偏移重试（最多 12 次）。
    """
    repo = str(repo or "").strip()
    relpath = str(relpath or "").strip()
    if not repo or not relpath:
        return {"ok": False, "error": "缺少仓库或文件路径"}
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    meta_path = Path(str(tmp) + ".json")
    url = _dl_url(source, repo, relpath)
    try:
        total, range_ok = _dl_probe(url, timeout=max(15, timeout))
        if not total or total <= 0:
            return {"ok": False, "error": "远端未返回文件大小（可能需要登录或文件不存在）"}
        if not range_ok:
            segments = 1
        segments = max(1, min(int(segments or 1), 16))

        # 断点信息
        segs = None
        if tmp.exists() and meta_path.is_file():
            try:
                m = json.loads(meta_path.read_text("utf-8"))
                if int(m.get("total") or 0) == total and m.get("segments"):
                    segs = [{"start": int(s["start"]), "end": int(s["end"]), "done": int(s.get("done") or 0)}
                            for s in m["segments"]]
            except Exception:
                segs = None
        if not segs:
            if tmp.exists():
                tmp.unlink()
            size = (total + segments - 1) // segments
            segs = [{"start": i * size, "end": min(total, (i + 1) * size), "done": 0}
                    for i in range(segments) if i * size < total]

        fh = open(tmp, "r+b" if tmp.exists() else "w+b")
        fh.seek(total - 1)
        fh.write(b"\x00")          # 预分配（稀疏），让进度/续传有稳定长度
        fh.seek(0)

        lock = threading.Lock()
        state = {"last": 0.0, "err": None}

        def report(force=False):
            now = time.time()
            if not force and now - state["last"] < 0.15:
                return
            state["last"] = now
            got = sum(s["done"] for s in segs)
            try:
                meta_path.write_text(json.dumps({"total": total, "url": url, "segments": segs}, ensure_ascii=False), "utf-8")
            except Exception:
                pass
            if progress:
                try:
                    progress(got, total)
                except Exception:
                    pass

        def run_seg(seg):
            pos = seg["start"] + seg["done"]
            attempts = 0
            while pos < seg["end"]:
                try:
                    headers = {"User-Agent": "LoomConsole/1.0"}
                    if pos > seg["start"] or len(segs) > 1 or seg["start"] > 0:
                        headers["Range"] = "bytes=%d-%d" % (pos, seg["end"] - 1)
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=max(10, timeout)) as r:
                        if r.status not in (200, 206):
                            raise IOError("HTTP %s" % r.status)
                        while pos < seg["end"]:
                            chunk = r.read(min(4 << 20, seg["end"] - pos))
                            if not chunk:
                                raise IOError("连接提前结束")
                            with lock:
                                fh.seek(pos)
                                fh.write(chunk)
                                seg["done"] += len(chunk)
                            pos += len(chunk)
                            report()
                    if len(segs) == 1:
                        return
                except Exception as e:
                    attempts += 1
                    if attempts >= 12:
                        state["err"] = "%s" % e
                        raise
                    time.sleep(min(15, 2.0 + 1.5 * attempts))
                    # 单流失败后若已支持 Range，改为分片重试
                    if len(segs) == 1:
                        raise

        report(force=True)
        errs = []
        if len(segs) == 1:
            run_seg(segs[0])
        else:
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=len(segs)) as ex:
                futs = [ex.submit(run_seg, s) for s in segs]
                for fu in futs:
                    try:
                        fu.result()
                    except Exception as e:
                        errs.append("%s" % e)
        fh.flush()
        fh.close()
        if errs:
            raise IOError("分片下载失败：" + "；".join(errs[:3]))
        report(force=True)
        os.replace(str(tmp), str(dest))
        try:
            meta_path.unlink()
        except Exception:
            pass
        return {"ok": True, "path": str(dest), "bytes": dest.stat().st_size}
    except Exception as e:
        try:
            fh.close()
        except Exception:
            pass
        return {"ok": False, "error": "下载失败: %s" % e}

