"""
NeuroAccess Backend v2.0 — 快速分析架构
- /analyze:  快速基础分析（无AI/无PDF/无PNG），3-10s返回
- /explain:  异步AI解释（Ollama三路并行）
- /export-pdf: 按需PDF生成
"""
import os
import sys
import re
import math
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), ".env"), override=True)
import concurrent.futures
import asyncio
import json
import zlib
import hashlib
import threading
import time as _time
from typing import Any, Optional, List, Dict

import numpy as np
from fastapi import FastAPI, UploadFile, File, Form, Request, Depends, Response
from fastapi.middleware.cors import CORSMiddleware

from utils import safe_float, to_jsonable, safe_name, normalize_language
from explanations import generate_explanations, template_beginner, template_student, template_research
import i18n


# ══════════════════════════════════════════════════════════════════
# 报告存储层（2026-11-27）
# 背景：reports.data 直接存整份报告 JSON，含 eegData（与 waveform_preview
# 完全重复的原始数组副本）与全分辨率波形。42 份报告 = 838MB，
# /api/reports/list 一次性 SELECT 全部 data → 2GB 内存机器直接 OOM 重启
# （pm2 重启 523 次、列表接口 94 秒后断连）。
# 改造：
#   · data_z  : zlib 压缩后的报告正文（eegData 已剥离），体积降 5~8 倍
#   · summary : 列表用的轻量摘要，列表接口只读这一列（毫秒级）
#   · data    : 迁移后置空，仅保留兼容读
# ══════════════════════════════════════════════════════════════════
_SUMMARY_ANALYSIS_KEYS = {
    "recording_duration_seconds", "duration_seconds", "duration",
    "channel_count", "sampling_rate", "confidence",
    "signal_quality_score", "file_name", "limitations",
}


def report_summary(rep: Dict[str, Any]) -> Dict[str, Any]:
    """列表页所需的最小字段集（不含波形/解释/频段等大字段）。"""
    out = {k: v for k, v in rep.items() if k not in ("analysis", "eegData")}
    an = rep.get("analysis") or {}
    wp = an.get("waveform_preview") or {}
    out["hasEegData"] = bool(rep.get("eegData") or (wp.get("channels") or {}))
    out["analysis"] = {k: v for k, v in an.items() if k in _SUMMARY_ANALYSIS_KEYS}
    return out


def pack_report(rep: Dict[str, Any]):
    """返回 (data_z, summary_json)。剥离 eegData 后 zlib 压缩。"""
    slim = {k: v for k, v in rep.items() if k != "eegData"}
    raw = json.dumps(slim, ensure_ascii=False).encode("utf-8")
    return zlib.compress(raw, 6), json.dumps(report_summary(rep), ensure_ascii=False)


def _unpack_row(row) -> Dict[str, Any]:
    """从 reports 行读出报告 dict，兼容 data_z（新）/ data（旧，纯文本）。"""
    if row is None:
        return {}
    try:
        keys = row.keys()
    except Exception:
        keys = []
    dz = None
    if "data_z" in keys:
        try:
            dz = row["data_z"]
        except Exception:
            dz = None
    if dz:
        try:
            return json.loads(zlib.decompress(dz).decode("utf-8"))
        except Exception:
            pass
    d = None
    if "data" in keys:
        d = row["data"]
    else:
        d = row[0]
    if not d:
        return {}
    if isinstance(d, (bytes, bytearray)):
        try:
            return json.loads(zlib.decompress(bytes(d)).decode("utf-8"))
        except Exception:
            return json.loads(bytes(d).decode("utf-8", "ignore"))
    return json.loads(d)


# ── AI 解释异步缓存 ────────────────────────────────────────────
_EXPLANATIONS_CACHE: Dict[str, Dict] = {}
_EXPLANATIONS_CACHE_ORDER: List[str] = []  # 按插入顺序记录 key
_EXPLANATIONS_CACHE_MAX = 50  # 最多缓存 50 个 AI 解释
# 磁盘持久化：后端重启（部署/崩溃）不丢 AI 文案，否则前端轮询拿到 None 就一直显示模板
_EXPLANATIONS_CACHE_FILE = os.path.join(os.path.dirname(__file__), "explanations_cache.json")
_EXPLANATIONS_LOCK = threading.Lock()

def _load_explanations_cache_from_disk():
    """模块启动时从磁盘恢复缓存（上次进程的 AI 文案）"""
    try:
        if os.path.exists(_EXPLANATIONS_CACHE_FILE):
            with open(_EXPLANATIONS_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _EXPLANATIONS_CACHE.update(data)
                _EXPLANATIONS_CACHE_ORDER.extend(list(data.keys()))
    except Exception:
        pass

def _persist_explanations_cache_to_disk():
    """把当前内存缓存写回磁盘（原子写：先写临时文件再替换）"""
    try:
        tmp = _EXPLANATIONS_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_EXPLANATIONS_CACHE, f, ensure_ascii=False)
        os.replace(tmp, _EXPLANATIONS_CACHE_FILE)
    except Exception:
        pass

def _cache_explanations(aid: str, data: Dict):
    """存入缓存（内存+磁盘），超出上限时删除最旧的"""
    global _EXPLANATIONS_CACHE_ORDER
    with _EXPLANATIONS_LOCK:
        _EXPLANATIONS_CACHE[aid] = data
        _EXPLANATIONS_CACHE_ORDER.append(aid)
        if len(_EXPLANATIONS_CACHE_ORDER) > _EXPLANATIONS_CACHE_MAX:
            old = _EXPLANATIONS_CACHE_ORDER.pop(0)
            _EXPLANATIONS_CACHE.pop(old, None)
        _persist_explanations_cache_to_disk()

# 模块加载时恢复上次进程的 AI 文案缓存（后端重启不丢）
_load_explanations_cache_from_disk()

# =====================================================================
# 分析进度上报（真实分步进度）
# ---------------------------------------------------------------------
# 背景：/api/analyze 是「一次请求跑完整个分析」，前端在整个请求期间只能显示
#       一根假进度条，用户看不出「现在在做什么」。
# 做法：前端发请求时带一个 progress_id（复用 report_id），后端在真实阶段边界
#       写入本表；前端并发轮询 /api/analysis/progress/{id} 读取真实阶段。
# 注意：只上报「阶段名」，不伪造百分比；百分比由前端按阶段权重线性插值展示。
# =====================================================================
_PROGRESS_STORE: Dict[str, Dict[str, Any]] = {}
_PROGRESS_LOCK = threading.Lock()
_PROGRESS_TTL = 900  # 15 分钟未更新即视为过期，下次写入时顺带清理

def _set_progress(pid: Optional[str], stage: str, analysis_id: Optional[str] = None, error: Optional[str] = None):
    """记录某个 progress_id 的当前真实阶段。任何异常都不得影响分析主流程。"""
    if not pid:
        return
    try:
        with _PROGRESS_LOCK:
            now = _time.time()
            # 顺带清理过期条目，避免内存无限增长
            if len(_PROGRESS_STORE) > 200:
                for k in [k for k, v in _PROGRESS_STORE.items() if now - v.get("ts", 0) > _PROGRESS_TTL]:
                    _PROGRESS_STORE.pop(k, None)
            cur = _PROGRESS_STORE.get(pid) or {"started": now}
            cur["stage"] = stage
            cur["ts"] = now
            if analysis_id:
                cur["analysis_id"] = analysis_id
            if error:
                cur["error"] = error
            _PROGRESS_STORE[pid] = cur
    except Exception:
        pass

# ── 验证码发送防重限流（内存级，比 DB 快）─────────────────
_code_rate_limit: Dict[str, float] = {}
_code_rate_lock = threading.Lock()

def _check_code_rate_limit(key: str, cooldown_sec: int = 3) -> bool:
    """检查指定 key 是否在冷却期内。返回 True=允许发送, False=需等待"""
    now = _time.time()
    with _code_rate_lock:
        # 每 10 次检查清理一次过期条目
        if len(_code_rate_limit) > 100:
            expiry = now - 10
            _code_rate_limit.clear()  # 清理全部（简单高效）
        last = _code_rate_limit.get(key)
        if last and (now - last) < cooldown_sec:
            return False  # 仍在冷却期，拒绝
        _code_rate_limit[key] = now
        return True

# =====================================================================
# 统一非医疗说明（7 语言）—— 报告页与示例分析都要带上，避免出现"报告看起来像诊断"的误读
# =====================================================================
NON_MEDICAL_DISCLAIMER = {
    "zh": "本报告仅用于 EEG 科普教育。NeuroAccess 面向教育与 EEG 素养，不是医疗诊断工具。EEG 数据不能单独用于诊断任何疾病。如有健康问题，请咨询专业医生。",
    "en": "This report is for EEG educational purposes only. NeuroAccess is designed for education and EEG literacy. It is not a medical diagnostic tool. EEG data alone cannot diagnose any disease. For health concerns, consult a qualified physician.",
    "es": "Este informe es solo para fines educativos de EEG. NeuroAccess está diseñado para la educación y la alfabetización en EEG. No es una herramienta de diagnóstico médico. Los datos de EEG por sí solos no pueden diagnosticar ninguna enfermedad. Si tiene inquietudes de salud, consulte a un médico cualificado.",
    "fr": "Ce rapport est uniquement destiné à l'éducation à l'EEG. NeuroAccess est conçu pour l'éducation et la littératie en EEG. Ce n'est pas un outil de diagnostic médical. Les données EEG seules ne permettent pas de diagnostiquer une maladie. En cas de préoccupation de santé, consultez un médecin qualifié.",
    "de": "Dieser Bericht dient ausschließlich der EEG-Bildung. NeuroAccess ist für Bildung und EEG-Kompetenz gedacht und kein medizinisches Diagnosewerkzeug. EEG-Daten allein können keine Krankheit diagnostizieren. Bei gesundheitlichen Bedenken wenden Sie sich an eine qualifizierte Ärztin oder einen qualifizierten Arzt.",
    "ja": "本レポートはEEG教育のみを目的としています。NeuroAccessは教育とEEGリテラシーのためのツールであり、医療診断ツールではありません。EEGデータ単独で病気を診断することはできません。健康上の懸念がある場合は、専門医にご相談ください。",
    "ko": "이 보고서는 EEG 교육 목적으로만 제공됩니다. NeuroAccess는 교육과 EEG 리터러시를 위한 도구이며 의료 진단 도구가 아닙니다. EEG 데이터만으로는 어떤 질병도 진단할 수 없습니다. 건강에 대한 우려가 있으면 전문 의료인과 상담하십시오.",
}


def _friendly_edf_error(e: Exception) -> str:
    """把 MNE / 解析库抛出的英文异常翻成用户能看懂的中文（2026-11-27）。

    线上表现：上传损坏的 .edf 时前端弹出 "Bad EDF file provided."，
    与站内其它中文提示不一致。这里只做已知几类的映射，未知原样返回。
    """
    msg = str(e) or ""
    low = msg.lower()
    if "bad edf file" in low:
        return "EDF 文件无法解析：文件可能不完整、已加密或不是标准 EDF 格式"
    if "no data" in low or "empty" in low:
        return "EDF 文件里没有可读取的采样数据"
    if "channel" in low and ("not found" in low or "missing" in low):
        return "EDF 文件的通道信息不完整，无法解析"
    if "unsupported" in low and "format" in low:
        return "不支持的文件格式，请上传 .edf 文件"
    return msg


def _bg_generate_explanations(aid: str, enhanced: Dict, lang: str, report_payload=None):
    """后台线程：生成 AI 解释并存入缓存；解释完成后把报告落库（含全分辨率波形）。

    report_payload 为 /api/analyze 构建的完整报告（analysis 目前是模板解释）。
    生成完成后用 AI 解释替换 analysis.explanations 再入库 —— 保证报告列表里
    只会出现"AI 解释已就绪"的报告，不会出现"解释还在生成"的半成品。
    即使生成失败，也会用模板解释入库，保证用户的分析结果不丢失。
    """
    def _save_report(payload: Dict):
        try:
            if not payload:
                return
            _conn = get_db()
            _dz, _sm = pack_report(payload.get("report") or {})
            _aid = str((((payload.get("report") or {}).get("analysis") or {}).get("analysis_id") or "")).strip()
            _conn.execute(
                """INSERT INTO reports (id, user_id, file_name, date, mode, quality, language, data, data_z, summary, analysis_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET data=excluded.data, data_z=excluded.data_z, summary=excluded.summary, analysis_id=excluded.analysis_id""",
                (payload.get("id"), payload.get("user_id"), payload.get("file_name"),
                 payload.get("date"), payload.get("mode") or "Beginner",
                 float(payload.get("quality") or 0) or 0, payload.get("language") or "zh",
                 "", _dz, _sm, _aid or None),
            )
            _conn.commit()
            _conn.close()
        except Exception as e:
            print(f"[BG-EXPLAIN] report save failed for {aid}: {e}", flush=True)

    try:
        explanations = generate_explanations(enhanced, lang)
        _cache_explanations(aid, {"explanations": explanations, "ready": True})
    except Exception as e:
        print(f"[BG-EXPLAIN] Failed for {aid}: {e}", flush=True)
        _cache_explanations(aid, {"explanations": None, "ready": True, "error": str(e)})
        explanations = None
    # 解释生成完成（或失败）后落库：用 AI 解释替换模板解释
    if report_payload:
        try:
            _rp = json.loads(json.dumps(report_payload, ensure_ascii=False))  # 深拷贝
            if explanations:
                _an = _rp.get("report", {}).get("analysis") or {}
                _an["explanations"] = explanations
            _save_report(_rp)
        except Exception as e:
            print(f"[BG-EXPLAIN] finalize report failed for {aid}: {e}", flush=True)

BASE_DIR   = os.path.dirname(__file__)
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = FastAPI(title="NeuroAccess Backend", version="2.0.0")


# ── 2026-11-25：分析并发限制（单进程 + CPU 密集，防止大文件把站点拖死）──
import threading as _threading
_ANALYSIS_SEM = _threading.Semaphore(2)
# 2026-12-05：**分析超过 60s 一律视为异常，直接中止**（用户明确要求）。
# 正常分析实测 63ch/125s = 1.5s，60s 已是 40 倍余量；超过说明文件异常/服务器卡住，
# 继续等只会让用户干耗，不如快速失败并提示重试。留环境变量便于排障时临时调大。
ANALYZE_TIMEOUT_S = int(os.getenv("ANALYZE_TIMEOUT_S", "60"))
_ANALYSIS_PATHS = ("/api/analyze", "/api/cases/analyze", "/api/try-sample")


@app.middleware("http")
async def _limit_analysis_concurrency(request, call_next):
    path = request.url.path
    if request.method == "POST" and any(path == x or path.startswith(x + "/") for x in _ANALYSIS_PATHS):
        if not _ANALYSIS_SEM.acquire(blocking=False):
            return _JSONResponse(
                status_code=429,
                content={"success": False, "error": "当前分析任务较多，请稍后重试（约 30 秒）"},
            )
        try:
            return await call_next(request)
        finally:
            _ANALYSIS_SEM.release()
    return await call_next(request)
app.add_middleware(CORSMiddleware, allow_origins=["https://neuroaccess.cloud", "http://localhost:3000"], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

# =====================================================================
# 安全防火墙（应用层）— 只拦截明确恶意/高频请求，不改任何现有功能
# 开关：环境变量 FIREWALL_ENABLED=0 可一键关闭（默认开启）
# =====================================================================
import collections as _collections
import urllib.parse as _urllib_parse
from fastapi.responses import JSONResponse as _JSONResponse

_FW_ENABLED = os.environ.get("FIREWALL_ENABLED", "1") == "1"

# 每 IP 限流（max_requests, window_seconds）
_FW_RATE = {
    "auth":    (15, 60),    # 登录/注册/验证码：防爆破
    "upload":  (10, 60),    # /api/analyze 文件分析：防滥用
    "poll":    (180, 60),   # AI 解释轮询（前端 3s×60 次）：须宽松
    "default": (300, 60),   # 普通 API
}
_FW_HITS: dict = {}
_FW_CLEANUP_COUNTER = 0

# 恶意/扫描器路径特征（不含本站任何真实路径）
_FW_BAD_PATH_MARKERS = (
    "/.env", "/.git/", "/.svn/", "/.aws/", "/.ssh/",
    "/wp-admin", "/wp-login.php", "/wp-content", "/wp-includes",
    "/phpmyadmin", "/pma/", "/adminer", "/manager/html", "/actuator",
    "/console", "/jenkins", "/solr/", "/web.config", "/server-status",
    "/server-info", "/etc/passwd", "/proc/self/", "/cgi-bin/", "/shell",
    "/webshell", "/cmd.php", "/shell.php", "/config.php", "/info.php",
    "/test.php", "/dump.sql", "/backup.zip", "/.htaccess", "/.bash_history",
    "/laravel", "/thinkphp", "/v1/", "/swagger", "/graphql",
)
# 查询串/URL 中的注入与 XSS 特征（只查 URL 与查询参数，不查请求体，避免误伤正常内容）
_FW_BAD_QUERY_PATTERNS = (
    "union select", "union+select", "union%20select", "union all select",
    "or 1=1", "or+1=1", "or 1=1--", "' or '", "select * from",
    "select+*+from", "drop table", "delete from", "insert into", "update set",
    "xp_cmdshell", "information_schema", "load_file", "into outfile",
    "benchmark(", "sleep(", "pg_sleep", "waitfor delay",
    "javascript:", "onerror=", "onload=", "onclick=", "<script", "</script>",
    "alert(", "document.cookie", "confirm(", "prompt(", "svg onload",
    "base64_decode", "eval(", "assert(", "system(", "passthru(", "shell_exec",
)
# 明确恶意扫描器 UA（收紧名单：只拦攻击工具，不误伤搜索引擎爬虫/合法自动化）
_FW_BAD_UA = (
    "sqlmap", "nikto", "nmap", "masscan", "gobuster", "dirb", "wfuzz",
    "acunetix", "nessus", "openvas", "burpsuite", "hydra", "medusa",
    "python-urllib", "libwww-perl", "zgrab", "expanse", "censys",
    "nuclei", "xray", "l9explore", "sqlmap", "fimap", "shelldump",
    "w3af", "wpscan", "joomscan", "aircrack", "metasploit",
)

def _fw_client_ip(request: Request) -> str:
    """取真实客户端 IP：Cloudflare 头优先，其次 X-Forwarded-For，最后 socket。"""
    cf = request.headers.get("cf-connecting-ip") or ""
    if cf:
        return cf.strip().split(",")[0][:64]
    # 2026-11-27：不再信任 X-Forwarded-For（客户端可伪造首段，等于可随意重置配额）。
    # 只认 Cloudflare 头 与 nginx 自己写入的 X-Real-IP。
    xri = request.headers.get("x-real-ip") or ""
    if xri:
        return xri.strip().split(",")[0][:64]
    if request.client:
        return (request.client.host or "0.0.0.0")[:64]
    return "0.0.0.0"

def _fw_group(path: str) -> str:
    # 2026-11-27：/api/auth/me 是前端每次挂载都要读的「我是谁」，属于只读接口，
    # 放进 15 次/分钟的 auth 组会导致正常用户刷新几次就吃到 429（连个人资料都读不到）。
    # logout 同理。二者走 default（300 次/分钟）。
    if path in ("/api/auth/me", "/api/auth/logout"):
        return "default"
    if path.startswith("/api/auth/"):
        return "auth"
    if (path == "/api/analyze" or path == "/api/explain" or path == "/api/try-sample"
            or path == "/api/cases/analyze"):
        # 都是昂贵接口（文件分析 / 最长180s的AI生成 / 示例分析 / 案例分析）→ 严一点防滥用
        return "upload"
    if path.startswith("/api/analysis/explanations/") or path.startswith("/api/analysis/explanation/"):
        # 前端轮询 3s×60 次 → 必须宽松
        return "poll"
    if path.startswith("/api/analysis/progress/"):
        # 分析期间前端高频轮询（~600ms）读取真实阶段 → 与 AI 解释轮询同组，必须宽松
        return "poll"
    return "default"

def _fw_rate_ok(ip: str, group: str, now: float) -> bool:
    limit, window = _FW_RATE[group]
    key = group + "|" + ip
    dq = _FW_HITS.get(key)
    if dq is None:
        dq = _collections.deque()
        _FW_HITS[key] = dq
    while dq and now - dq[0] > window:
        dq.popleft()
    if len(dq) >= limit:
        return False
    dq.append(now)
    return True

def _fw_cleanup(now: float):
    global _FW_CLEANUP_COUNTER
    _FW_CLEANUP_COUNTER += 1
    if _FW_CLEANUP_COUNTER % 200 != 0 and len(_FW_HITS) < 20000:
        return
    stale = [k for k, dq in _FW_HITS.items() if not dq or now - dq[-1] > 3600]
    for k in stale:
        del _FW_HITS[k]


# ── 游客分析配额（2026-10-18）─────────────────────────────────────────
# 需求：游客最多分析 3 次。按客户端 IP 计数，落盘到 JSON（PM2 重启不清零）。
# 登录用户不受此限。计数点：/api/analyze（上传文件分析）与 /api/try-sample（示例分析）。
GUEST_ANALYSIS_LIMIT = 3
_GUEST_QUOTA_PATH = os.path.join(BASE_DIR, "guest_quota.json")
_guest_quota_cache: Optional[Dict[str, int]] = None
_QUOTA_COUNTED_RIDS: set = set()   # 已计过费的 report_id（幂等去重）


def _guest_quota_load() -> Dict[str, int]:
    global _guest_quota_cache
    if _guest_quota_cache is None:
        try:
            with open(_GUEST_QUOTA_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            _guest_quota_cache = data if isinstance(data, dict) else {}
        except Exception:
            _guest_quota_cache = {}
    return _guest_quota_cache


def _guest_cookie_id(request: Request) -> str:
    """读取设备标识 cookie（na_guest_id）。没有返回空串。"""
    try:
        v = request.cookies.get("na_guest_id") or ""
        return v.strip()[:64]
    except Exception:
        return ""


def _quota_ip(ip: str) -> str:
    """2026-11-27：配额用的 IP 归一化。

    同一个宽带换 IPv6 地址（后缀变化）就会变成「新设备」，实测可无限刷配额。
    这里把 IPv6 归到 /64 网段，换地址不再重置；IPv4 保持完整地址（不合并到 /24，
    避免误伤同一运营商 NAT 下的真实用户）。
    """
    try:
        import ipaddress
        a = ipaddress.ip_address(ip)
        if a.version == 6:
            return str(ipaddress.ip_network(str(a) + "/64", strict=False))
    except Exception:
        pass
    return ip

def _guest_quota_used(ip: str) -> int:
    try:
        return int(_guest_quota_load().get(ip, 0))
    except Exception:
        return 0


def _guest_quota_used_any(gid: str, ip: str) -> int:
    """配额 = IP 与设备 cookie 两条线里**用得更多的那条**。

    2026-10-18：用户要求「防止三次用完后退出、重新以游客形式登录又刷新三次」。
    - 只用 IP：换网络（VPN/移动数据）就能重置。
    - 只用 cookie：退出不影响，但无痕窗口会重置。
    - 两条一起取 max：退出/重登不重置（cookie 还在、IP 没变），换 IP 也刷不掉（cookie 记得），
      无痕也刷不掉（IP 记得）。只有「换网络 + 清 cookie」同时做才能绕过，成本已经足够高。
    """
    ip = _quota_ip(ip)
    q = _guest_quota_load()
    by_ip = max(int(q.get("ip:" + ip, 0) or 0), int(q.get(ip, 0) or 0))  # 兼容旧格式（裸 IP 键）
    by_id = int(q.get("gid:" + gid, 0) or 0) if gid else 0
    return max(by_ip, by_id)


def _guest_quota_add(ip: str, gid: str = "", rid: str = "", sig: str = "") -> int:
    """记一次游客用量。**按 report_id 幂等**：同一次分析无论请求发几遍只计一次。

    2026-10-18：用户报「只分析了一次，刷新后显示三次都用完了」。
    ⇒ 前端在某些情况下会把同一个 report_id 的 `/api/analyze` 发多次（重试/重复触发），
    原来的实现每收到一次请求就 +1，于是**一次上传被记成 3 次**。
    """
    # 2026-11-27：同一份文件（按「文件名+大小」签名）重复上传，不重复扣次数。
    # 注意：游客结果本来就不落库，所以这里只省配额，不会复用上一次的分析结果。
    _sig_key = ""
    if sig:
        _sig_key = "sig:" + sig
        _q = _guest_quota_load()
        if _q.get(_sig_key):
            return _guest_quota_used_any(gid, ip)
    global _guest_quota_cache
    if rid:
        if rid in _QUOTA_COUNTED_RIDS:
            return _guest_quota_used_any(gid, ip)
        _QUOTA_COUNTED_RIDS.add(rid)
        if len(_QUOTA_COUNTED_RIDS) > 5000:
            _QUOTA_COUNTED_RIDS.clear()
    q = _guest_quota_load()
    by_ip = max(int(q.get("ip:" + ip, 0) or 0), int(q.get(ip, 0) or 0)) + 1
    q["ip:" + ip] = by_ip
    q.pop(ip, None)  # 清掉旧格式键，避免重复计数
    if gid:
        q["gid:" + gid] = max(int(q.get("gid:" + gid, 0) or 0), by_ip - 1) + 1
    if sig:
        q["sig:" + sig] = 1
    try:
        from datetime import datetime as _dt
        _dk = "day:" + ip + ":" + _dt.utcnow().strftime("%Y-%m-%d")
        q[_dk] = int(q.get(_dk, 0) or 0) + 1
    except Exception:
        pass
    print(f"[GUEST-QUOTA] +1 ip={ip} gid={gid[:8]} rid={rid or '-'} => used={by_ip}", flush=True)
    try:
        tmp = _GUEST_QUOTA_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(q, f)
        os.replace(tmp, _GUEST_QUOTA_PATH)
    except Exception as e:
        print(f"[GUEST-QUOTA] save failed: {e}", flush=True)
    return by_ip


def _guest_quota_block(ip: str, gid: str = "") -> Optional[Dict[str, Any]]:
    """已用满则返回给前端的错误体；否则 None。"""
    # 2026-11-27：单 IP 每日硬上限（即使清 cookie / 换浏览器也拦得住）
    try:
        from datetime import datetime as _dt
        _q = _guest_quota_load()
        _day = int(_q.get("day:" + ip + ":" + _dt.utcnow().strftime("%Y-%m-%d"), 0) or 0)
        if _day >= 8:
            return {"success": False, "error": "今日该网络的免费分析次数已用完，请明天再试或注册账号",
                    "guest": True, "limit": 8, "used": _day, "remaining": 0}
    except Exception:
        pass
    used = _guest_quota_used_any(gid, ip)
    if used >= GUEST_ANALYSIS_LIMIT:
        return {
            "success": False,
            "error": "guest_quota_exhausted",
            "message": f"游客模式最多可分析 {GUEST_ANALYSIS_LIMIT} 个文件，已用完。注册后不限次数。",
            "limit": GUEST_ANALYSIS_LIMIT,
            "used": used,
        }
    return None


@app.middleware("http")
async def security_firewall(request: Request, call_next):
    """防火墙主入口：命中即 403/429，其余原样放行。"""
    if not _FW_ENABLED:
        return await call_next(request)
    now = _time.time()
    path = request.url.path
    # 1) 危险 HTTP 方法
    if request.method in ("TRACE", "CONNECT", "TRACK"):
        return _JSONResponse(status_code=405, content={"detail": "请求方法不允许"})
    # 2) 恶意路径/路径穿越/空字节
    raw_lower = path.lower()
    try:
        decoded_lower = _urllib_parse.unquote(path).lower()
    except Exception:
        decoded_lower = raw_lower
    if any(m in raw_lower or m in decoded_lower for m in _FW_BAD_PATH_MARKERS):
        return _JSONResponse(status_code=403, content={"detail": "请求被防火墙拦截"})
    if "/../" in decoded_lower or "/..%2f" in raw_lower or "%2e%2e" in raw_lower or "%00" in raw_lower or "\x00" in decoded_lower:
        return _JSONResponse(status_code=403, content={"detail": "请求被防火墙拦截"})
    # 3) 查询串注入/XSS 特征（先 URL 解码，再匹配）
    try:
        q = _urllib_parse.unquote(request.url.query).lower().replace("+", " ")
    except Exception:
        q = request.url.query.lower()
    if any(p in q for p in _FW_BAD_QUERY_PATTERNS) or "\x00" in q or "\r" in q or "\n" in q:
        return _JSONResponse(status_code=403, content={"detail": "请求被防火墙拦截"})
    # 4) 明确恶意扫描器 UA
    ua = (request.headers.get("user-agent") or "").lower()
    # 健康检查不受 UA 黑名单影响（本机监控常用 python-urllib，之前每 5 秒被 403 刷日志）
    if any(b in ua for b in _FW_BAD_UA) and path not in ("/api/health", "/health"):
        return _JSONResponse(status_code=403, content={"detail": "请求被防火墙拦截"})
    # 5) 请求体大小护栏（只读 Content-Length 头，不影响上传流式传输）
    cl = request.headers.get("content-length")
    if cl and cl.isdigit():
        size = int(cl)
        ct = (request.headers.get("content-type") or "").lower()
        if "multipart" in ct:
            if size > 260 * 1024 * 1024:
                return _JSONResponse(status_code=413, content={"detail": "文件过大"})
        elif size > 20 * 1024 * 1024:
            return _JSONResponse(status_code=413, content={"detail": "请求体过大"})
    # 6) 健康检查与 CORS 预检免限流（但不免上面 1-5 的恶意检查）
    if path in ("/", "/api/health", "/health") or request.method == "OPTIONS":
        return await call_next(request)
    # 7) 限流
    ip = _fw_client_ip(request)
    if not _fw_rate_ok(ip, _fw_group(path), now):
        return _JSONResponse(status_code=429, content={"success": False, "error": "请求过于频繁，请稍后再试", "detail": "请求过于频繁，请稍后再试"})
    _fw_cleanup(now)
    return await call_next(request)


# 导入分析引擎
try:
    from analysis import analyze_edf
except Exception as _e:
    analyze_edf = None
    ANALYSIS_IMPORT_ERROR = str(_e)
else:
    ANALYSIS_IMPORT_ERROR = ""

MAX_FILE_SIZE = 200 * 1024 * 1024  # 200MB

# =================================================================
# File upload
# =================================================================

def save_upload(file: UploadFile, lang: str = "zh") -> Dict[str, Any]:
    """保存上传文件（仅接受 .edf）"""
    # 格式错误时适配 7 种语言的错误提示
    _EXT_ERR = {
        "zh": "不支持的文件格式: {}，仅支持 .edf 格式",
        "en": "Unsupported file format: {}. Only .edf is supported",
        "es": "Formato no compatible: {}. Solo se admite .edf",
        "fr": "Format non pris en charge: {}. Seul .edf est accepté",
        "de": "Nicht unterstütztes Format: {}. Nur .edf wird unterstützt",
        "ja": "サポートされていない形式: {}。.edf のみ対応しています",
        "ko": "지원되지 않는 형식: {}。.edf만 지원됩니다",
    }
    _EMPTY_ERR = {
        "zh": "未提供文件", "en": "No file provided",
        "es": "No se proporcionó ningún archivo", "fr": "Aucun fichier fourni",
        "de": "Keine Datei bereitgestellt", "ja": "ファイルが提供されていません",
        "ko": "파일이 제공되지 않았습니다",
    }
    if not file or not file.filename:
        return {"success": False, "error": _EMPTY_ERR.get(lang, _EMPTY_ERR["en"])}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext != ".edf":
        return {"success": False, "error": _EXT_ERR.get(lang, _EXT_ERR["en"]).format(ext)}
    import uuid
    stored_name = f"{uuid.uuid4().hex[:10]}_{safe_name(file.filename)}"
    path = os.path.join(UPLOAD_DIR, stored_name)
    try:
        content = file.file.read()
        if not content:
            return {"success": False, "error": "文件为空，请重新上传"}
        if len(content) > MAX_FILE_SIZE:
            return {"success": False, "error": f"File too large ({len(content)/1024/1024:.1f}MB). Max 200MB."}
        with open(path, "wb") as f:
            f.write(content)
    except Exception as e:
        return {"success": False, "error": f"文件保存失败: {e}"}
    return {"success": True, "path": path, "file_name": file.filename,
            "stored_name": stored_name, "file_size_mb": round(os.path.getsize(path)/1024/1024, 3)}


# =================================================================
# Analysis helpers (enhance_analysis — 不变)
# =================================================================

def _dominant_band(bp: Dict[str, float]) -> str:
    if not bp: return "unknown"
    try: return max(bp, key=lambda k: safe_float(bp[k]))
    except Exception: return "unknown"

def _freq_distribution(bp: Dict[str, float]) -> Dict[str, str]:
    if not bp: return {}
    total = sum(safe_float(v) for v in bp.values())
    if total == 0: return {k: "0%" for k in bp}
    return {k: f"{safe_float(v)/total*100:.1f}%" for k, v in bp.items()}

def _compute_literacy_scores(data: Dict, quality: Dict, bp: Dict) -> Dict[str, Any]:
    # Use actual signal-quality components so each literacy score is differentiated.
    # Old logic used the single signal_quality_score for 4 of 5 scores, producing identical values.
    qd = quality.get("quality_details") or {}
    snr_c = safe_float(qd.get("snr_component"), 0)
    cons_c = safe_float(qd.get("consistency_component"), 0)
    spec_c = safe_float(qd.get("spectral_component"), 0)
    base_c = safe_float(qd.get("base_score"), 0)
    art_c = safe_float(qd.get("artifact_penalty"), 0)
    int_c = safe_float(qd.get("integrity_penalty"), 0)
    drift_c = safe_float(qd.get("drift_penalty"), 0)

    # Each score uses a distinct combination of components → all values differ.
    # Component ranges (user-specified): snr 0~15, cons 0~10, spec 0~15, base 0~25,
    #   artifact 0~10, integrity 0~15, drift 0~10. Multipliers adjusted to preserve
    #   score range (~0-100) via old_max/new_max ratio.
    reliability = max(5, min(100, cons_c * 8.0 + base_c * 0.8 - int_c * 3.333 - drift_c * 1.6))          # 可靠性评估
    clarity = max(5, min(100, snr_c * 6.667 - art_c * 5.0 + 5.0))                                              # 信号清晰度（降低伪影权重，避免正常噪声直接压到0）
    beginner = max(0, min(100, base_c * 2.0 + cons_c * 5.0 - art_c * 3.0 - int_c * 0.8))              # 入口友好度：保底 8，减少伪影/完整性惩罚
    research = max(5, min(100, snr_c * 3.333 + spec_c * 1.667 + cons_c * 2.0 - drift_c * 1.6))           # 研究可用性
    noise_complexity = max(0, min(100, art_c * 5.25 + int_c * 2.0 + drift_c * 1.2))                      # 噪声复杂度

    return {
        "learning_readability_score": round(reliability, 1),
        "signal_clarity_score": round(clarity, 1),
        "beginner_friendliness_score": round(beginner, 1),
        "research_usefulness_score": round(research, 1),
        "noise_complexity_score": round(noise_complexity, 1),
    }

def _compute_confidence(data: Dict, sq: Any, quality: Dict, lang: str) -> Dict[str, str]:
    s = safe_float(sq, -1)
    reasons = []
    if s < 55: reasons.append(i18n.get_signal_quality_text(lang, "low_signal_quality"))
    if s >= 80: reasons.append(i18n.get_signal_quality_text(lang, "stable_waveform"))
    nc = len(quality.get("noisy_channels") or [])
    if nc > 3: reasons.append(i18n.get_signal_quality_text(lang, "multiple_noisy_channels"))
    if s >= 90: level = "High"
    elif s >= 55: level = "Moderate"
    else: level = "Low"
    return {"level": level, "reason": "; ".join(reasons) or i18n.get_signal_quality_text(lang, "stable_metrics")}

def enhance_analysis(raw: Dict[str, Any], language: str = "zh") -> Dict[str, Any]:
    data = raw
    overview = data.get("overview", data)
    quality = data.get("signal_quality", data)
    raw_bp = data.get("frequency_analysis", {}).get("bandpower") or data.get("bandpower") or {}
    bp_normalized: Dict[str, float] = {}
    if isinstance(raw_bp, dict):
        for std_key, variants in {"delta":["delta"], "theta":["theta"], "alpha":["alpha"], "beta":["beta"]}.items():
            for v in variants:
                if v in raw_bp:
                    bp_normalized[std_key] = safe_float(raw_bp[v])
                    break
    bp_total = sum(bp_normalized.values())
    bp_percent = {k: f"{v/bp_total*100:.1f}%" for k, v in bp_normalized.items()} if bp_total > 0 else {k: "0%" for k in bp_normalized}
    # 频率分布：优先使用后端原始全频谱列表（[{frequency,power}]）；
    # 若该列表缺失/为空，则按频段功率合成（delta/theta/alpha/beta 中心频率），
    # 确保频率分布图始终有数据，不会因旧报告或字段缺失而显示空白。
    _raw_fd = data.get("frequency_analysis", {}).get("frequency_distribution")
    if not isinstance(_raw_fd, list) or len(_raw_fd) == 0:
        _band_centers = {"delta": 2.5, "theta": 6.5, "alpha": 10.0, "beta": 22.0}
        _raw_fd = [
            {"frequency": float(fc), "power": float(safe_float(bp_normalized.get(b, 0.0)))}
            for b, fc in _band_centers.items() if b in bp_normalized
        ]
    frequency_analysis = to_jsonable({
        "bandpower": bp_normalized, "bandpower_percent": bp_percent,
        "dominant_band": _dominant_band(bp_normalized),
        "frequency_distribution": to_jsonable(_raw_fd),
        "frequency_distribution_array": to_jsonable(_raw_fd),
        "average_bandpower": to_jsonable(data.get("frequency_analysis", {}).get("average_bandpower") or bp_normalized),
    })
    literacy_scores = _compute_literacy_scores(data, quality, bp_normalized)
    sq = quality.get("signal_quality_score") or data.get("signal_quality_score")
    _sqf = safe_float(sq)
    sq3 = round(_sqf, 3) if _sqf is not None else None  # 评分源头截位到 3 位小数，前端/存储/AI 全用舍入值
    confidence = _compute_confidence(data, sq, quality, language)
    cannot_tell = to_jsonable(data.get("what_this_data_cannot_tell") or ["智商","性格","心理健康","疾病","情绪","ADHD","抑郁症"])
    return to_jsonable({
        "file_name": overview.get("filename") or data.get("file_name") or "Unknown",
        "channel_count": overview.get("channel_count") or data.get("channel_count") or 0,
        "sampling_rate": overview.get("sampling_rate") or data.get("sampling_rate") or 0,
        "duration": overview.get("duration") or data.get("duration") or "Unknown",
        "channel_names": overview.get("channel_names") or data.get("channel_names") or [],
        "signal_quality_score": sq3,
        "noisy_channels": quality.get("noisy_channels") or [],
        "possible_artifacts": quality.get("possible_artifacts") or [],
        "clipping_detected": quality.get("clipping_detected", False),
        "high_frequency_noise": quality.get("high_frequency_noise", False),
        "bandpower": bp_normalized, "bandpower_percent": bp_percent,
        "frequency_analysis": frequency_analysis,
        "eeg_literacy_scores": literacy_scores,
        "confidence": confidence,
        "limitations": i18n.get_limitations(language),
        "what_this_data_cannot_tell": cannot_tell,
        "waveform_preview": to_jsonable(data.get("waveform_preview", {})),
        "band_waveforms": to_jsonable(data.get("band_waveforms", {})),
        "signal_quality": to_jsonable({
            "signal_quality_score": sq3,
            "noisy_channels": quality.get("noisy_channels") or [],
            "clipping_detected": quality.get("clipping_detected", False),
            "possible_artifacts": quality.get("possible_artifacts") or [],
            "high_frequency_noise": quality.get("high_frequency_noise", False),
            "quality_details": quality.get("quality_details", {}),
        }),
    })


# =================================================================
# Routes
# =================================================================

@app.get("/")
def root():
    return {"success": True, "service": "NeuroAccess Backend", "version": "2.0.0",
            "model": "deepseek/deepseek-v4-flash"}

@app.get("/api/health")
@app.get("/health")  # 兼容旧版健康检查
def health():
    # 修复：不再实时调用 OpenRouter（外部 API 偶发 >5s 时 /health 超时，
    # health-check 只等 5s → 误判后端死亡 → 重启 → 正在生成的报告丢失）。
    # 只检查 key 是否配置 + 分析引擎是否可用，毫秒级返回。
    openrouter_ok = bool(os.getenv("OPENROUTER_API_KEY"))
    return {"success": True, "ollama": openrouter_ok, "openrouter": openrouter_ok,
            "analysis_available": analyze_edf is not None}


# 临时：下载样本 EEG 文件（仅 /tmp/eeg_samples/*.edf 和 /tmp/natural_samples.tar.gz）
@app.get("/api/sample-file")
async def sample_file(name: str = "natural_samples.tar.gz"):
    import os
    from fastapi.responses import FileResponse
    # 只允许 /tmp/ 下的文件
    allowed = {"/tmp/natural_samples.tar.gz", "/tmp/eeg_samples/natural_v7.edf", "/tmp/eeg_samples/natural_v9.edf",
               "/tmp/eeg_samples/natural_v10.edf", "/tmp/eeg_samples/natural_v11.edf"}
    for p in allowed:
        if p.endswith(name) and os.path.exists(p):
            return FileResponse(p, filename=os.path.basename(p))
    return {"error": "File not found"}


# =================================================================
# v2.0: /analyze — 快速基础分析（无AI/无PDF/无PNG）
# =================================================================

def require_user_id(request: Request):
    """FastAPI 依赖：认证启用时校验 Bearer token 并返回 user_id；禁用时返回 None（游客可访问）。

    作为依赖注入时会在解析请求体（Form/File/JSON）之前执行，保证未登录请求直接 401。
    采用 request: Request 读取 Authorization 头（而非 Depends(security)），以便在本文件靠前位置定义，
    避免 analyze 端点（定义较早）引用到尚未定义的依赖。
    """
    if not AUTH_AVAILABLE:
        return None
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录后再操作")
    token = auth_header.split(" ", 1)[1]
    payload = verify_token(token)
    if not payload or "sub" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    try:
        uid = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    if not get_user_by_id(uid):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在或已注销")
    return uid


def optional_user_id(request: Request):
    """FastAPI 依赖（游客可用端点专用）：有有效 token → 返回 uid；无 token/无效 → 返回 None。

    与 require_user_id 的区别：绝不抛 401。用于「无需登录即可体验」的功能
    （例如游客分析示例 EEG）：游客拿到完整分析体验，但不落库、不绑定账户。
    """
    if not AUTH_AVAILABLE:
        return None
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    try:
        payload = verify_token(auth_header.split(" ", 1)[1])
        if not payload or "sub" not in payload:
            return None
        uid = int(payload["sub"])
        if not get_user_by_id(uid):
            return None
        return uid
    except Exception:
        return None


# =====================================================================
# 游客波形稠密缓存（进程内存 LRU + TTL）
# ---------------------------------------------------------------------
# 背景：游客分析不落库（_report_payload=None），/api/waveform-data 按报告 ID 查
#       DB 必然 miss ⇒ 前端只能拿响应里那份降采样波形（大文件 ~43 点/秒）自绘，
#       观感比登录报告页（DB 稠密 ~160 点/秒）差一截 —— 用户实测判定「不像」。
# 做法：分析完成时把**稠密** waveform_preview 存进程内存（存 JSON 串，
#       比 Python 浮点列表省 3~4 倍内存）；/api/waveform-data 对
#       "guest-<analysis_id>" 前缀（前端 GuestResultView 既有命名）查这份缓存。
# 上限：总字节预算 _GUEST_WAVE_MAX_BYTES，超出删最旧；单条 TTL 30 分钟。
#       重启后缓存清空 ⇒ 前端自动回退本地稀疏渲染（与旧行为一致，优雅降级）。
# =====================================================================
_GUEST_WAVE_CACHE: Dict[str, str] = {}
_GUEST_WAVE_ORDER: list = []
_GUEST_WAVE_STAMPS: Dict[str, float] = {}
_GUEST_WAVE_LOCK = threading.Lock()
_GUEST_WAVE_MAX_BYTES = 48 * 1024 * 1024   # 最坏 63ch/123s ≈ 9MB/份，预算内可放 ~5 份
_GUEST_WAVE_TTL = 1800.0                   # 30 分钟


def _cache_guest_wave(aid: str, wp) -> None:
    """游客分析完成后缓存稠密波形（只存内存，不落盘）。"""
    if not aid or not isinstance(wp, dict) or not (wp.get("channels") or {}):
        return
    try:
        blob = json.dumps(wp, separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return
    if len(blob) > _GUEST_WAVE_MAX_BYTES:
        return
    with _GUEST_WAVE_LOCK:
        if aid not in _GUEST_WAVE_CACHE:
            _GUEST_WAVE_ORDER.append(aid)
        _GUEST_WAVE_CACHE[aid] = blob
        _GUEST_WAVE_STAMPS[aid] = _time.time()
        total = sum(len(v) for v in _GUEST_WAVE_CACHE.values())
        while len(_GUEST_WAVE_ORDER) > 1 and total > _GUEST_WAVE_MAX_BYTES:
            old = _GUEST_WAVE_ORDER.pop(0)
            total -= len(_GUEST_WAVE_CACHE.pop(old, "") or "")
            _GUEST_WAVE_STAMPS.pop(old, None)


def _get_guest_wave(aid: str):
    """取游客稠密波形；过期/不存在返回 None。"""
    if not aid:
        return None
    with _GUEST_WAVE_LOCK:
        blob = _GUEST_WAVE_CACHE.get(aid)
        if blob is None:
            return None
        if _time.time() - _GUEST_WAVE_STAMPS.get(aid, 0.0) > _GUEST_WAVE_TTL:
            if aid in _GUEST_WAVE_ORDER:
                _GUEST_WAVE_ORDER.remove(aid)
            _GUEST_WAVE_CACHE.pop(aid, None)
            _GUEST_WAVE_STAMPS.pop(aid, None)
            return None
    try:
        return json.loads(blob)
    except Exception:
        return None


def _downsample_waveform_preview(wp, target_pts=800, pts_per_sec=120, byte_budget=3000000):
    """Downsample waveform_preview time series to shrink /api/analyze JSON.

    `target_pts` is a FLOOR, not a cap. A fixed 800-point cap is duration-blind and
    ruined long recordings: a 55 s clip @256 Hz collapsed to 14.5 Hz effective, and
    the client (>=1200 vertices per 10 s page, see buildWaveformSvg COLS) could only
    draw ~133 vertices across 1300 px — a bare polyline that looks nothing like EEG.
    Scale the budget with duration instead (~120 pts/s matches the client's 1200
    vertices/page ceiling), bounded by a JSON byte budget (~9 B per sample as
    serialized) so the payload stays in the same ballpark as the old worst case.

    2026-10-19: byte_budget 1.5MB → 3MB. 实测 64ch/125s 真实文件在 1.5MB 下只分到
    ~2600 点（21 点/秒），渲染出的波形缺高频细节、观感稀疏（用户判「假」，与
    8ch 测试文件的 120 点/秒差距悬殊）。3MB 后同文件 ~5200 点（42 点/秒），
    α 节律（8-13Hz）完整保留。客户端 localStorage 有自己的预算裁剪
    （reports-storage.ts，MAX_WP_PTS=4000/通道），不会因此爆仓。

    Values are also rounded to 3 decimals: the raw float64 output of analysis.py
    serialises as 19-char numbers ("-123.45678901234567"), which tripled the payload
    for no visible benefit — buildWaveformSvg renders with toFixed(2).

    Full-resolution waveform stays in DB, read by /api/waveform-image (SVG) endpoint."""
    if not wp or not isinstance(wp, dict):
        return wp
    times = wp.get("times") or []
    chs = wp.get("channels") or {}
    n = len(times)
    if n <= target_pts or not chs:
        return wp
    nch = max(1, len(chs))
    try:
        dur = float(wp.get("duration_seconds") or 0) or 0.0
    except Exception:
        dur = 0.0
    want = int(round(dur * pts_per_sec)) if dur > 0 else target_pts
    budget = max(target_pts, int(byte_budget / (9.0 * nch)))
    keep = max(target_pts, min(want, budget, 20000))
    if n > keep:
        step = n / keep
        idxs = [min(n - 1, int(round(i * step))) for i in range(keep)]
        new_times = [round(times[i], 6) for i in idxs]
        new_chs = {name: [round(vals[i], 3) for i in idxs] for name, vals in chs.items()}
    else:
        # 点数已足够：不抽稀，只压缩数值精度（纯显示用途，客户端按 toFixed(2) 画）
        new_times = [round(t, 6) for t in times]
        new_chs = {name: [round(v, 3) for v in vals] for name, vals in chs.items()}
    out = dict(wp)
    out["times"] = new_times
    out["channels"] = new_chs
    return out


@app.get("/api/guest-quota")
def guest_quota(request: Request, response: Response):
    """游客分析配额状态（0..limit）。带 Bearer token 视为登录用户 ⇒ unlimited。

    ⚠️ 这里**不能**用 `Depends(security)` —— `security` 在文件更靠后的鉴权段才定义，
    放在本函数的签名里会在模块导入阶段就 NameError，导致整个后端起不来（2026-10-18 踩过）。

    同时负责**下发设备标识 cookie**（na_guest_id）：配额按「IP」和「设备 cookie」两条线取 max，
    这样退出重登、无痕窗口、单换 IP 都刷不掉次数（见 _guest_quota_used_any）。
    """
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer ") and len(auth) > 10:
        return {"success": True, "guest": False, "unlimited": True,
                "limit": GUEST_ANALYSIS_LIMIT, "used": 0, "remaining": GUEST_ANALYSIS_LIMIT}

    ip = _fw_client_ip(request)
    gid = _guest_cookie_id(request)
    if not gid:
        import uuid as _uuid
        gid = _uuid.uuid4().hex
        try:
            response.set_cookie("na_guest_id", gid, max_age=86400 * 365,
                                httponly=True, samesite="lax", secure=True, path="/")
        except Exception:
            pass
    used = _guest_quota_used_any(gid, ip)
    return {"success": True, "guest": True, "unlimited": False,
            "limit": GUEST_ANALYSIS_LIMIT, "used": used,
            "remaining": max(0, GUEST_ANALYSIS_LIMIT - used),
            "ip": _quota_ip(ip)}


@app.post("/api/analyze")
async def analyze(request: Request, file: UploadFile = File(...), language: str = Form("zh"), report_id: str = Form(None), progress_id: str = Form(None), current_user_id: Optional[int] = Depends(optional_user_id)):
    """
    快速分析 EDF 文件（v2.0）
    - 不调用 Ollama AI
    - 不生成 PDF
    - 不生成 PNG 波形图
    - 只用前 60s 数据做分析
    - 超时：60s（ThreadPoolExecutor）

    返回：overview + signal_quality + frequency_analysis + waveform_preview

    分步进度：客户端可传 progress_id（通常复用 report_id），随后轮询
    GET /api/analysis/progress/{progress_id} 读取真实阶段名。
    """
    # ── Auth（AUTH 启用时必须登录；关闭时游客可分析，便于本地开发）──
    # 鉴权由 Depends(require_user_id) 在解析请求体（Form/File）之前完成：无 token/账号已注销 → 401

    # 进度上报用的 key：优先 progress_id，其次 report_id（前端两者通常相同）
    pid = progress_id or report_id

    # ── 游客配额：最多 3 次（登录用户不限）─────────────────────
    # 2026-10-18 用户要求。按 IP 计数、落盘持久化；失败的分析不消耗配额（见下方只在成功时 _add）。
    _guest_ip = _fw_client_ip(request)
    _guest_gid = _guest_cookie_id(request)
    if current_user_id is None:
        _blk = _guest_quota_block(_guest_ip, _guest_gid)
        if _blk:
            _set_progress(pid, "error", error=_blk["message"])
            return _blk

    # ── 保存文件 ─────────────────────────────────────────────────
    lang = normalize_language(language)
    _set_progress(pid, "receiving")          # 服务器已收完上传字节，正在落盘
    saved = save_upload(file, lang)
    file_path = saved.get("path")
    file_name = saved.get("file_name", "unknown")

    # 2026-11-27：命中「下载包预设缓存」→ 直接返回结果。
    # 仍走完整上传/分析体验，但不再跑 MNE、不再调用 AI、不扣游客配额。
    try:
        import hashlib as _hl
        if file_path and os.path.exists(file_path):
            _fh = open(file_path, "rb")
            _h = _hl.sha256(_fh.read()).hexdigest()
            _fh.close()
            _cp = os.path.join(BASE_DIR, "preset_cache", _h + ".json")
            if os.path.exists(_cp):
                _cf = open(_cp, "r", encoding="utf-8")
                _cached = json.load(_cf)
                _cf.close()
                _cached["file_name"] = file_name
                _cached["cached"] = True
                try:
                    os.remove(file_path)
                except Exception:
                    pass
                print(f"[PRESET] hit {file_name} {_h[:12]}", flush=True)
                return _cached
    except Exception as _pe:
        print("[PRESET] lookup failed:", _pe, flush=True)
    
    if not saved.get("success"):
        _set_progress(pid, "error", error=saved.get("error", "Unknown error"))
        return {"success": False, "file_name": file.filename or "unknown",
                "error": saved.get("error", "Unknown error")}
    
    try:
        if analyze_edf is None:
            _set_progress(pid, "error", error="analyze_edf not available")
            return {"success": False, "file_name": file_name,
                    "error": f"analyze_edf not available: {ANALYSIS_IMPORT_ERROR}"}
        
        # ── 分析（60s 超时）──────────────────────────────────────
        # 修复：不能用 future.result() 同步等待 —— 那会阻塞整个事件循环
        # （/health 5s 超时 → health-check 重启后端 → AI 解释线程被杀 → 报告丢失）。
        try:
            raw_result = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: analyze_edf(
                        file_path, lang,
                        progress_cb=(lambda st: _set_progress(pid, st)),
                    ),
                ),
                timeout=ANALYZE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            _set_progress(pid, "error", error=f"Analysis timed out ({ANALYZE_TIMEOUT_S}s)")
            return {"success": False, "file_name": file_name,
                    f"error": f"Analysis timed out ({ANALYZE_TIMEOUT_S}s). File may be too large or corrupted."}
        
        # ── 增强输出 ─────────────────────────────────────────────
        _set_progress(pid, "report")         # 汇总：质量评分 / 素养评分 / 概览
        enhanced = enhance_analysis(raw_result, lang)
        
        # ── 模板解释（立即可用）──────────────────────────────────
        template_explanations = {
            lang: {"beginner": template_beginner(enhanced, lang),
                   "student": template_student(enhanced, lang),
                   "research": template_research(enhanced, lang)},
            "en": {"beginner": template_beginner(enhanced, "en"),
                   "student": template_student(enhanced, "en"),
                   "research": template_research(enhanced, "en")},
        }
        
        # ── 生成 analysis_id（供 /explain 轮询）──────────────────
        analysis_id = hashlib.md5((file_path + str(_time.time())).encode()).hexdigest()[:12]
        _cache_explanations(analysis_id, {"explanations": None, "ready": False})
        # 游客（无账户）不落库 ⇒ 把稠密波形存内存缓存，供 /api/waveform-data 按页取；
        # 登录用户报告（含稠密波形）在下方存 DB，走 DB 查询即可，不必进缓存。
        if current_user_id is None:
            _cache_guest_wave(analysis_id, enhanced.get("waveform_preview"))
        # 让前端能顺带拿到 analysis_id（用于 AI 解释轮询），同时把阶段推进到"报告已生成"
        _set_progress(pid, "report", analysis_id=analysis_id)
        
        analysis_out = {
            **enhanced,
            "explanations": template_explanations,
            "analysis_id": analysis_id,
            "disclaimer": NON_MEDICAL_DISCLAIMER,
            "file_size_mb": saved.get("file_size_mb", 0) or raw_result.get("file_size_mb", 0),
        }
        
        # ── 服务端落地全分辨率波形（供 /api/waveform-image SVG 端点使用）──
        # 响应只回传降采样预览，避免 6MB JSON 卡死前端；全分辨率存 DB，SVG 端点读 DB。
        # 注意：报告在后台线程生成完 AI 解释后才入库 —— 保证报告列表不会出现
        # "解释还在生成"的半成品报告。
        _report_payload = None
        try:
            _wp = analysis_out.get("waveform_preview") or {}
            _eeg = {
                "success": True,
                "file_name": file_name,
                "channel_names": analysis_out.get("channel_names", []),
                "sampling_rate": analysis_out.get("sampling_rate"),
                "duration_seconds": analysis_out.get("duration_seconds"),
                "times": _wp.get("times", []),
                "channels": _wp.get("channels", {}),
                "total_channels": len(analysis_out.get("channel_names", []) or []),
                "total_samples": len(_wp.get("times", []) or []),
            }
            _saved_report = {
                "id": report_id or analysis_id,
                "fileName": file_name,
                "date": _time.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "Beginner",
                "quality": analysis_out.get("signal_quality_score", 0) or 0,
                "language": lang,
                "analysis": analysis_out,
                "eegData": _eeg,
            }
            _report_payload = {
                "id": report_id or analysis_id,
                "user_id": current_user_id,
                "file_name": file_name,
                "date": _saved_report["date"],
                "mode": "Beginner",
                "quality": float(analysis_out.get("signal_quality_score", 0) or 0),
                "language": lang,
                "report": _saved_report,
            }
        except Exception as _se:
            print("[analyze] report payload build skipped:", _se)

        # 游客（无账户）不落库：清掉 payload，AI 解释仍生成并可轮询，
        # 但报告只存在于本次会话（前端提示 "Create an account to save this report"）。
        if not current_user_id:
            _report_payload = None

        # ── 后台异步生成 AI 解释（完成后自动落库）──────────────
        _set_progress(pid, "ai", analysis_id=analysis_id)
        threading.Thread(target=_bg_generate_explanations,
                        args=(analysis_id, enhanced, lang, _report_payload), daemon=True).start()

        # 响应只回传降采样后的波形预览（~800 点/通道），大幅减小 JSON 体积
        resp_analysis = dict(analysis_out)
        resp_analysis["waveform_preview"] = _downsample_waveform_preview(analysis_out.get("waveform_preview"), 800)
        # 分析成功才消耗一次游客配额（失败/报错不计）
        if current_user_id is None:
            _guest_quota_add(_quota_ip(_guest_ip), _guest_gid, str(pid or ""), str(file_name or ""))
        return {"success": True, "file_name": file_name, "analysis": resp_analysis,
                "guest": not bool(current_user_id)}
        
    except ValueError as e:
        _msg = _friendly_edf_error(e)
        _set_progress(pid, "error", error=_msg)
        return {"success": False, "file_name": file_name, "error": _msg}
    except Exception as e:
        import traceback
        _set_progress(pid, "error", error=f"Internal server error: {str(e)}")
        return {"success": False, "file_name": file_name,
                "error": f"Internal server error: {str(e)}",
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}
    finally:
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
        except Exception:
            pass


# =================================================================
# 游客体验：示例 EEG（Sample EEG）—— 无需登录即可跑完整分析
# 说明：只读取 backend/samples/ 下的固定文件，不接受用户上传；
#       游客分析结果不落库（不写 reports 表），只保留内存缓存供轮询。
# =================================================================
SAMPLES_DIR = os.path.join(BASE_DIR, "samples")

# 每项只放「事实性」信息：文件名/通道数/采样率/时长/来源/许可。
# 面向用户的多语言名称与说明由前端展示层负责（后端不编造医学标签）。
SAMPLE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "clean": {
        "id": "clean",
        "file": "sample_clean_alpha_8ch.edf",
        "channels": 8, "sampling_rate": 250, "duration_sec": 20.0,
        "kind": "synthetic",
        "source": "Synthetic — generated by the NeuroAccess EEG simulator",
        "license": "CC0 1.0 (synthetic data, no rights reserved)",
        "recording": "8 channels · 250 Hz · 20 s · eyes-closed alpha rhythm, minimal noise",
    },
    "noisy": {
        "id": "noisy",
        "file": "sample_noisy_artifacts_8ch.edf",
        "channels": 8, "sampling_rate": 250, "duration_sec": 20.0,
        "kind": "synthetic",
        "source": "Synthetic — generated by the NeuroAccess EEG simulator (with artifacts)",
        "license": "CC0 1.0 (synthetic data, no rights reserved)",
        "recording": "8 channels · 250 Hz · 20 s · high noise + eye-blink / muscle / power-line artifacts",
    },
    "frequency": {
        "id": "frequency",
        "file": "sample_real_eegmmidb_S002R04.edf",
        "channels": 64, "sampling_rate": 160, "duration_sec": 123.0,
        "kind": "real",
        "source": "PhysioNet EEG Motor Movement/Imagery Dataset (EEGMMIDB) v1.0.0, record S002R04",
        "license": "Open Data Commons Attribution License v1.0 (ODC-BY 1.0)",
        "recording": "64 channels · 160 Hz · 123 s · resting / motor task recording (no diagnosis labels)",
    },
}


def _samples_payload():
    out = []
    for key, meta in SAMPLE_REGISTRY.items():
        p = os.path.join(SAMPLES_DIR, meta["file"])
        item = {k: v for k, v in meta.items() if k != "file"}
        item["available"] = os.path.exists(p)
        out.append(item)
    return out


@app.get("/api/samples")
def api_samples():
    """示例 EEG 列表（无需登录）。只返回事实性元数据。"""
    return {"success": True, "samples": _samples_payload()}


@app.post("/api/try-sample")
async def try_sample(request: Request):
    """游客体验：分析内置示例 EEG。无需登录；结果不落库。"""
    pid: Optional[str] = None
    try:
        try:
            body = await request.json()
        except Exception:
            body = {}
        sid = str(body.get("sample") or "clean")
        pid = body.get("progress_id")
        meta = SAMPLE_REGISTRY.get(sid)
        if not meta:
            _set_progress(pid, "error", error=f"Unknown sample: {sid}")
            return {"success": False, "error": f"Unknown sample: {sid}"}
        path = os.path.join(SAMPLES_DIR, meta["file"])
        if not os.path.exists(path):
            _set_progress(pid, "error", error="Sample file missing on server")
            return {"success": False, "error": "Sample file missing on server"}
        if analyze_edf is None:
            _set_progress(pid, "error", error="analyze_edf not available")
            return {"success": False, "error": f"analyze_edf not available: {ANALYSIS_IMPORT_ERROR}"}
        lang = normalize_language(body.get("language") or "zh")

        _set_progress(pid, "receiving")
        try:
            raw_result = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: analyze_edf(
                        path, lang,
                        progress_cb=(lambda st: _set_progress(pid, st)),
                    ),
                ),
                timeout=ANALYZE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            _set_progress(pid, "error", error=f"Analysis timed out ({ANALYZE_TIMEOUT_S}s)")
            return {"success": False, "error": f"Analysis timed out ({ANALYZE_TIMEOUT_S}s)."}

        _set_progress(pid, "report")
        enhanced = enhance_analysis(raw_result, lang)
        template_explanations = {
            lang: {"beginner": template_beginner(enhanced, lang),
                   "student": template_student(enhanced, lang),
                   "research": template_research(enhanced, lang)},
            "en": {"beginner": template_beginner(enhanced, "en"),
                   "student": template_student(enhanced, "en"),
                   "research": template_research(enhanced, "en")},
        }
        analysis_id = hashlib.md5((path + str(_time.time())).encode()).hexdigest()[:12]
        _cache_explanations(analysis_id, {"explanations": None, "ready": False})
        # 游客报告不落库 ⇒ 把稠密波形存内存缓存，供 /api/waveform-data 按页取
        # （前端 rid = "guest-<analysis_id>"；没有这步游客只能渲染降采样波形）
        _cache_guest_wave(analysis_id, enhanced.get("waveform_preview"))
        _set_progress(pid, "report", analysis_id=analysis_id)

        analysis_out = {
            **enhanced,
            "explanations": template_explanations,
            "analysis_id": analysis_id,
            "disclaimer": NON_MEDICAL_DISCLAIMER,
            "file_size_mb": raw_result.get("file_size_mb", 0),
        }
        # 后台生成 AI 解释（report_payload=None → 不写数据库，游客报告不入库）
        _set_progress(pid, "ai", analysis_id=analysis_id)
        threading.Thread(target=_bg_generate_explanations,
                         args=(analysis_id, enhanced, lang, None), daemon=True).start()

        resp = dict(analysis_out)
        resp["waveform_preview"] = _downsample_waveform_preview(analysis_out.get("waveform_preview"), 800)
        return {"success": True, "guest": True, "sample": {k: v for k, v in meta.items() if k != "file"},
                "file_name": meta["file"], "analysis": resp}
    except ValueError as e:
        _set_progress(pid, "error", error=str(e))
        return {"success": False, "error": str(e)}
    except Exception as e:
        import traceback
        _set_progress(pid, "error", error=f"Internal server error: {str(e)}")
        return {"success": False, "error": f"Internal server error: {str(e)}",
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}


# =================================================================
# 案例库：真实公开数据集片段（免登录分析）
# ---------------------------------------------------------------------
# 每个 .edf 都是从公开 EEG 数据集中裁剪出的固定片段，只做「时间窗裁剪 +
# 标准 EDF 重写」，未改动信号内容，未滤波、未合成。
# 来源（数据集 / 记录号 / 许可 / 引用 / 官方标注）见同目录 DATASET_PROVENANCE.json，
# 每个片段的实测指标见 MEASURED_METRICS.json。
# 与 /api/try-sample 一致：免登录、结果不落库。
# =================================================================
CASES_DIR = os.path.join(BASE_DIR, "cases")

_CHB_LIC = "Open Data Commons Attribution License v1.0 (ODC-By 1.0)"
_CHB_CITE = ("Guttag, J. (2010). CHB-MIT Scalp EEG Database (version 1.0.0). "
             "PhysioNet. doi:10.13026/C2K01R")
_DS_LIC = "CC0 1.0 (public domain dedication)"
_DS_CITE = ("Miltiadous, A. et al. (2023). A Dataset of Scalp EEG Recordings of Alzheimer's "
            "Disease, Frontotemporal Dementia and Healthy Subjects from Routine EEG. "
            "Data, 8(6), 95. doi:10.3390/data8060095")

CASE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "c1": {
        "id": "c1", "file": "chbmit_chb01_03_seizure.edf",
        "dataset": "CHB-MIT Scalp EEG Database v1.0.0",
        "dataset_url": "https://physionet.org/content/chbmit/1.0.0/",
        "record": "chb01_03",
        "subject": "11-year-old female, focal epilepsy (case chb01)",
        "annotation": "Seizure onset 2996 s, offset 3036 s (annotated by the dataset)",
        "license": _CHB_LIC, "citation": _CHB_CITE,
        "channels": 23, "sampling_rate": 256, "duration_sec": 55.0, "kind": "seizure",
    },
    "c2": {
        "id": "c2", "file": "chbmit_chb01_04_seizure.edf",
        "dataset": "CHB-MIT Scalp EEG Database v1.0.0",
        "dataset_url": "https://physionet.org/content/chbmit/1.0.0/",
        "record": "chb01_04",
        "subject": "11-year-old female, focal epilepsy (case chb01)",
        "annotation": "Seizure onset 1467 s, offset 1494 s (annotated by the dataset)",
        "license": _CHB_LIC, "citation": _CHB_CITE,
        "channels": 23, "sampling_rate": 256, "duration_sec": 42.0, "kind": "seizure",
    },
    "c3": {
        "id": "c3", "file": "chbmit_chb01_15_seizure.edf",
        "dataset": "CHB-MIT Scalp EEG Database v1.0.0",
        "dataset_url": "https://physionet.org/content/chbmit/1.0.0/",
        "record": "chb01_15",
        "subject": "11-year-old female, focal epilepsy (case chb01)",
        "annotation": "Seizure onset 1732 s, offset 1772 s (annotated by the dataset)",
        "license": _CHB_LIC, "citation": _CHB_CITE,
        "channels": 23, "sampling_rate": 256, "duration_sec": 55.0, "kind": "seizure",
    },
    "c4": {
        "id": "c4", "file": "chbmit_chb01_02_interictal.edf",
        "dataset": "CHB-MIT Scalp EEG Database v1.0.0",
        "dataset_url": "https://physionet.org/content/chbmit/1.0.0/",
        "record": "chb01_02",
        "subject": "11-year-old female, focal epilepsy (case chb01)",
        "annotation": "No seizure in this record; window taken far from any annotated seizure",
        "license": _CHB_LIC, "citation": _CHB_CITE,
        "channels": 23, "sampling_rate": 256, "duration_sec": 55.0, "kind": "interictal",
    },
    "c5": {
        "id": "c5", "file": "ds004504_sub-001_alzheimer.edf",
        "dataset": "OpenNeuro ds004504 — EEG of Alzheimer's disease, FTD and healthy subjects",
        "dataset_url": "https://openneuro.org/datasets/ds004504",
        "record": "sub-001",
        "subject": "Alzheimer's disease group (A), MMSE 16, 57-year-old female",
        "annotation": "Eyes-closed resting-state EEG, first 60 s",
        "license": _DS_LIC, "citation": _DS_CITE,
        "channels": 19, "sampling_rate": 500, "duration_sec": 60.0, "kind": "alzheimers",
    },
    "c6": {
        "id": "c6", "file": "ds004504_sub-002_alzheimer.edf",
        "dataset": "OpenNeuro ds004504 — EEG of Alzheimer's disease, FTD and healthy subjects",
        "dataset_url": "https://openneuro.org/datasets/ds004504",
        "record": "sub-002",
        "subject": "Alzheimer's disease group (A), MMSE 22, 78-year-old female",
        "annotation": "Eyes-closed resting-state EEG, first 60 s",
        "license": _DS_LIC, "citation": _DS_CITE,
        "channels": 19, "sampling_rate": 500, "duration_sec": 60.0, "kind": "alzheimers",
    },
    "c7": {
        "id": "c7", "file": "ds004504_sub-066_ftd.edf",
        "dataset": "OpenNeuro ds004504 — EEG of Alzheimer's disease, FTD and healthy subjects",
        "dataset_url": "https://openneuro.org/datasets/ds004504",
        "record": "sub-066",
        "subject": "Frontotemporal dementia group (F), MMSE 20, 73-year-old male",
        "annotation": "Eyes-closed resting-state EEG, first 60 s",
        "license": _DS_LIC, "citation": _DS_CITE,
        "channels": 19, "sampling_rate": 500, "duration_sec": 60.0, "kind": "ftd",
    },
    "c8": {
        "id": "c8", "file": "ds004504_sub-037_control.edf",
        "dataset": "OpenNeuro ds004504 — EEG of Alzheimer's disease, FTD and healthy subjects",
        "dataset_url": "https://openneuro.org/datasets/ds004504",
        "record": "sub-037",
        "subject": "Healthy control group (C), MMSE 30, 57-year-old male",
        "annotation": "Eyes-closed resting-state EEG, first 60 s",
        "license": _DS_LIC, "citation": _DS_CITE,
        "channels": 19, "sampling_rate": 500, "duration_sec": 60.0, "kind": "control",
    },
    # 2026-11-10：新增两个「初级」教学案例（合成数据，明确标注，非真实被试）
    "c9": {
        "id": "c9", "file": "sim_clean_alpha_8ch.edf",
        "dataset": "NeuroAccess EEG Simulator (synthetic teaching data)",
        "dataset_url": "https://neuroaccess.cloud/eeg-simulator",
        "record": "sim-alpha-8ch",
        "subject": "Synthetic signal — not a real participant recording",
        "annotation": "Synthetic 20 s segment dominated by alpha rhythm (8-13 Hz)",
        "license": "CC0 1.0 (synthetic data, no rights reserved)",
        "citation": "Generated by the NeuroAccess EEG simulator",
        "channels": 8, "sampling_rate": 250, "duration_sec": 20.0, "kind": "simulated",
    },
    "c10": {
        "id": "c10", "file": "sim_artifacts_8ch.edf",
        "dataset": "NeuroAccess EEG Simulator (synthetic teaching data)",
        "dataset_url": "https://neuroaccess.cloud/eeg-simulator",
        "record": "sim-artifacts-8ch",
        "subject": "Synthetic signal — not a real participant recording",
        "annotation": "Synthetic 20 s segment with eye-blink / muscle / line-noise artifacts",
        "license": "CC0 1.0 (synthetic data, no rights reserved)",
        "citation": "Generated by the NeuroAccess EEG simulator",
        "channels": 8, "sampling_rate": 250, "duration_sec": 20.0, "kind": "simulated",
    },
}


def _cases_payload():
    out = []
    for key, meta in CASE_REGISTRY.items():
        p = os.path.join(CASES_DIR, meta["file"])
        item = {k: v for k, v in meta.items() if k != "file"}
        item["available"] = os.path.exists(p)
        out.append(item)
    return out


@app.get("/api/cases")
def api_cases():
    """案例库数据集清单（无需登录）。只返回事实性元数据。"""
    return {"success": True, "cases": _cases_payload()}


_CASE_WAVE_CACHE: Dict[str, Any] = {}

@app.get("/api/cases/waveform")
def cases_waveform(case_id: str = "", page: int = 0):
    """案例对应的**原始波形数据**（JSON），供前端用 buildWaveformSvg 自绘。

    2026-10-18：用户指出「案例库只看得到分析、看不到原始数据，看不到原始数据
    分析就没有意义」。这里把案例片段**原样**吐给前端，让用户能对着波形核对频段结论。
    纯本地计算（读 EDF + 抽点），**不调用任何 AI、不消耗 token**；首次请求后按案例缓存。
    """
    meta = CASE_REGISTRY.get(case_id)
    if not meta:
        return {"success": False, "error": f"Unknown case: {case_id}"}
    wp = _CASE_WAVE_CACHE.get(case_id)
    if wp is None:
        try:
            from analysis import fast_preview_window
            path = os.path.join(CASES_DIR, meta["file"])
            if not os.path.exists(path):
                return {"success": False, "error": "Case file missing on server"}
            wp = fast_preview_window(path, duration_sec=float(meta.get("duration_sec") or 55.0))
            _CASE_WAVE_CACHE[case_id] = wp
        except Exception as e:
            return {"success": False, "error": str(e)}

    chs = wp.get("channels") or {}
    times = wp.get("times") or []
    names = list(chs.keys())
    if not names or len(times) < 2:
        return {"success": False, "error": "No waveform data"}

    t0_all = float(times[0])
    dur_all = max(float(times[-1]) - t0_all, 1e-9)
    if dur_all > 30 and page >= 0:
        total_pages = max(1, int(math.ceil(dur_all / 10.0)))
        page = max(0, min(int(page), total_pages - 1))
        w0 = t0_all + page * 10.0
        w1 = min(t0_all + dur_all, w0 + 10.0)
        from bisect import bisect_left
        i0 = bisect_left(times, w0)
        i1 = min(len(times), bisect_left(times, w1) + 1)
    else:
        i0, i1 = 0, len(times)

    return {
        "success": True,
        "times": [float(t) for t in times[i0:i1]],
        "channels": {c: [float(v) for v in chs[c][i0:i1]] for c in names},
        "channelNames": names,
        "samplingRate": wp.get("sampling_rate"),
        "durationSec": float(meta.get("duration_sec") or 0),
        "totalPages": max(1, int(math.ceil(dur_all / 10.0))) if dur_all > 30 else 1,
    }


@app.post("/api/cases/analyze")
async def analyze_case(request: Request):
    """分析案例库中的真实公开数据集片段。无需登录；结果不落库。"""
    pid: Optional[str] = None
    try:
        try:
            body = await request.json()
        except Exception:
            body = {}
        cid = str(body.get("case_id") or "")
        pid = body.get("progress_id")
        meta = CASE_REGISTRY.get(cid)
        if not meta:
            _set_progress(pid, "error", error=f"Unknown case: {cid}")
            return {"success": False, "error": f"Unknown case: {cid}"}
        path = os.path.join(CASES_DIR, meta["file"])
        if not os.path.exists(path):
            _set_progress(pid, "error", error="Case file missing on server")
            return {"success": False, "error": "Case file missing on server"}
        if analyze_edf is None:
            _set_progress(pid, "error", error="analyze_edf not available")
            return {"success": False, "error": f"analyze_edf not available: {ANALYSIS_IMPORT_ERROR}"}
        lang = normalize_language(body.get("language") or "zh")

        _set_progress(pid, "receiving")
        try:
            raw_result = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: analyze_edf(
                        path, lang,
                        progress_cb=(lambda st: _set_progress(pid, st)),
                    ),
                ),
                timeout=ANALYZE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            _set_progress(pid, "error", error=f"Analysis timed out ({ANALYZE_TIMEOUT_S}s)")
            return {"success": False, "error": f"Analysis timed out ({ANALYZE_TIMEOUT_S}s)."}

        _set_progress(pid, "report")
        enhanced = enhance_analysis(raw_result, lang)
        template_explanations = {
            lang: {"beginner": template_beginner(enhanced, lang),
                   "student": template_student(enhanced, lang),
                   "research": template_research(enhanced, lang)},
            "en": {"beginner": template_beginner(enhanced, "en"),
                   "student": template_student(enhanced, "en"),
                   "research": template_research(enhanced, "en")},
        }
        analysis_id = hashlib.md5((path + "case" + str(_time.time())).encode()).hexdigest()[:12]
        _cache_explanations(analysis_id, {"explanations": None, "ready": False})
        _set_progress(pid, "report", analysis_id=analysis_id)

        analysis_out = {
            **enhanced,
            "explanations": template_explanations,
            "analysis_id": analysis_id,
            "disclaimer": NON_MEDICAL_DISCLAIMER,
            "file_size_mb": raw_result.get("file_size_mb", 0),
        }
        # 后台生成 AI 解释（report_payload=None → 不写数据库）
        _set_progress(pid, "ai", analysis_id=analysis_id)
        threading.Thread(target=_bg_generate_explanations,
                         args=(analysis_id, enhanced, lang, None), daemon=True).start()

        resp = dict(analysis_out)
        resp["waveform_preview"] = _downsample_waveform_preview(analysis_out.get("waveform_preview"), 800)
        return {"success": True, "guest": True, "case": {k: v for k, v in meta.items() if k != "file"},
                "file_name": meta["file"], "analysis": resp}
    except ValueError as e:
        _set_progress(pid, "error", error=str(e))
        return {"success": False, "error": str(e)}
    except Exception as e:
        import traceback
        _set_progress(pid, "error", error=f"Internal server error: {str(e)}")
        return {"success": False, "error": f"Internal server error: {str(e)}",
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}


# =================================================================
# v2.0: /explain — AI 解释（前端收到基础分析后再调用）
# =================================================================
@app.post("/api/explain")
async def explain(request: Request):
    """
    为已有分析结果生成 AI 解释（Ollama 三路并行）
    
    输入 JSON:
        {"analysis": {...}, "language": "zh"}
    
    返回:
        {"success": true, "explanations": {"zh": {"beginner": "...", "student": "...", "research": "..."}, "en": {...}}}
    
    超时: 180s
    """
    try:
        body = await request.json()
    except Exception:
        return {"success": False, "error": "Invalid JSON body"}
    
    analysis_data = body.get("analysis", {})
    language = normalize_language(body.get("language", "zh"))
    
    if not analysis_data:
        return {"success": False, "error": "Missing 'analysis' field"}
    
    # ── 180s 超时解析（修复：await 化，避免阻塞事件循环 180s）──
    try:
        explanations = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(
                None, generate_explanations, analysis_data, language),
            timeout=180,
        )
    except asyncio.TimeoutError:
            # 超时时用模板解释兜底
            explanations = {
                language: {
                    "beginner": template_beginner(analysis_data, language),
                    "student": template_student(analysis_data, language),
                    "research": template_research(analysis_data, language),
                },
                "en": {
                    "beginner": template_beginner(analysis_data, "en"),
                    "student": template_student(analysis_data, "en"),
                    "research": template_research(analysis_data, "en"),
                }
            }
            return {"success": True, "explanations": explanations,
                    "warning": "AI explanation timed out. Template explanations used instead."}
    
    return {"success": True, "explanations": explanations}


# =================================================================
# 分析进度查询端点（真实分步进度）
# 前端在 /api/analyze 进行期间轮询本端点，用来展示「现在在做什么」。
# 只暴露阶段名与时间戳，不含任何用户数据。
# =================================================================

@app.get("/api/analysis/progress/{progress_id}")
async def get_progress(progress_id: str):
    with _PROGRESS_LOCK:
        cur = _PROGRESS_STORE.get(progress_id)
        if cur:
            cur = dict(cur)
    if not cur:
        return {"success": False, "error": "Unknown progress id"}
    cur["success"] = True
    return cur


# =================================================================
# AI 解释轮询端点（兼容旧版 polling 方式）
# =================================================================

@app.get("/api/analysis/explanations/{analysis_id}")
async def get_explanations(analysis_id: str, request: Request):
    # 2026-12-01：已落库报告的解释必须本人令牌才能读；游客分析/案例分析（未落库）保持匿名，
    # 否则会打断 GuestResultView 与 AnalyzeCasePanel 的轮询。
    try:
        from auth import get_db, verify_token
        _conn = get_db()
        _owners = [r[0] for r in _conn.execute("SELECT user_id FROM reports WHERE analysis_id=?", (analysis_id,)).fetchall()]
        _conn.close()
        if _owners:
            _auth = request.headers.get("authorization") or ""
            _uid = None
            if _auth.lower().startswith("bearer "):
                _payload = verify_token(_auth.split(" ", 1)[1].strip())
                if _payload:
                    _uid = int(_payload["sub"])
            if _uid is None or _uid not in _owners:
                return {"success": False, "error": "Unknown analysis_id"}
    except Exception:
        pass
    cached = _EXPLANATIONS_CACHE.get(analysis_id)
    if cached is None:
        # 重启后内存缓存为空 → 从磁盘恢复
        _load_explanations_cache_from_disk()
        cached = _EXPLANATIONS_CACHE.get(analysis_id)
    if cached is None:
        return {"success": False, "error": "Unknown analysis_id"}
    if cached.get("ready"):
        return {"success": True, "explanations": cached.get("explanations"),
                "error": cached.get("error")}
    return {"success": True, "explanations": None}


# =================================================================
# v2.0: /export-pdf — 按需 PDF 生成
# =================================================================

@app.post("/api/export-pdf")
async def export_pdf(request: Request):
    """按需生成 PDF 报告（用户点击 Export PDF 时调用）"""
    try:
        body = await request.json()
    except Exception:
        return {"success": False, "error": "Invalid JSON body"}
    
    analysis_data = body.get("analysis", {})
    language = body.get("language", "zh")
    
    if not analysis_data:
        return {"success": False, "error": "Missing 'analysis' field"}
    
    # ── 使用模板解释生成 PDF（不调 Ollama）────────────────────
    try:
        t_beginner = template_beginner(analysis_data, language)
        t_student = template_student(analysis_data, language)
        t_research = template_research(analysis_data, language)
    except Exception:
        t_beginner = "EEG analysis report"
        t_student = "See details in the app."
        t_research = "See details in the app."
    
    # ── 生成简化 PDF ────────────────────────────────────────────
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas as pdf_canvas
        from reportlab.lib.units import mm
        import io
        import base64
        
        buf = io.BytesIO()
        c = pdf_canvas.Canvas(buf, pagesize=A4)
        width, height = A4
        y = height - 30 * mm
        
        c.setFont("Helvetica-Bold", 16)
        c.drawString(20 * mm, y, f"NeuroAccess EEG Report — {analysis_data.get('file_name', 'Unknown')}")
        y -= 25
        
        c.setFont("Helvetica", 10)
        c.drawString(20 * mm, y, f"Date: {analysis_data.get('date', 'N/A')}  |  Quality: {analysis_data.get('signal_quality_score', 'N/A')}")
        y -= 20
        
        c.setFont("Helvetica-Bold", 12)
        c.drawString(20 * mm, y, "Beginner Explanation")
        y -= 16
        c.setFont("Helvetica", 9)
        for line in t_beginner.split("\n")[:15]:
            c.drawString(22 * mm, y, line[:120])
            y -= 12
            if y < 30 * mm:
                c.showPage()
                y = height - 30 * mm
                c.setFont("Helvetica", 9)
        
        y -= 15
        c.setFont("Helvetica-Bold", 12)
        c.drawString(20 * mm, y, "Student Explanation")
        y -= 16
        c.setFont("Helvetica", 9)
        for line in t_student.split("\n")[:15]:
            c.drawString(22 * mm, y, line[:120])
            y -= 12
            if y < 30 * mm:
                c.showPage()
                y = height - 30 * mm
                c.setFont("Helvetica", 9)
        
        c.showPage()
        c.save()
        buf.seek(0)
        pdf_b64 = base64.b64encode(buf.read()).decode('utf-8')
        
        return {"success": True, "pdf_base64": pdf_b64, "filename": f"{analysis_data.get('file_name', 'report')}.pdf"}
        
    except ImportError:
        return {"success": False, "error": "PDF generation library (reportlab) not installed"}
    except Exception as e:
        return {"success": False, "error": f"PDF generation failed: {str(e)}"}


# =================================================================
# EEG Viewer (保持不变)
# =================================================================

@app.post("/api/eeg/viewer")
async def eeg_viewer(request: Request, file: UploadFile = File(...), duration: float = Form(30.0)):
    file_path = None
    try:
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return {"success": False, "error": "请先登录"}
        token = auth_header.split(" ", 1)[1]
        if not AUTH_AVAILABLE:
            return {"success": False, "error": "认证模块不可用"}
        payload = verify_token(token)
        if not payload:
            return {"success": False, "error": "登录凭证已过期，请重新登录"}

        saved = save_upload(file, lang)
        if not saved.get("success"):
            return {"success": False, "error": saved.get("error", "文件上传失败")}
        file_path = saved["path"]
        file_name = saved.get("file_name", "unknown")

        # 格式无关加载（EDF/BDF/GDF），统一转为 μV
        from analysis import _load_raw_any, _raw_to_uv, _pick_eeg_channels, MAX_PREVIEW_CHANNELS
        raw = _load_raw_any(file_path, preload=True)

        # Select EEG channels（支持 256 导联帽）
        picks = _pick_eeg_channels(raw, max_channels=MAX_PREVIEW_CHANNELS)
        raw.pick(picks)
        ch_names = [raw.ch_names[i] for i in range(len(raw.ch_names))]
        n_ch = len(ch_names)

        sfreq = float(raw.info['sfreq'])
        total_duration = raw.times[-1] if len(raw.times) > 0 else 0
        n_samples = min(int(sfreq * duration), raw.n_times)

        # 统一转 μV（GDF 已为 μV，MNE EDF/BDF 为 V → ×1e6 已在 _raw_to_uv 内处理）
        data_uv = _raw_to_uv(raw, start=0, stop=n_samples)  # shape (n_ch, n_samples)
        times = raw.times[:n_samples]

        max_points = 8000
        if len(times) > max_points:
            step = len(times) // max_points
            data_uv = data_uv[:, ::step]
            times = times[::step]

        channels_data = {}
        for i, ch_name in enumerate(ch_names):
            channels_data[ch_name] = data_uv[i].tolist()
        
        return to_jsonable({
            "success": True, "file_name": file_name,
            "channel_names": ch_names, "sampling_rate": round(sfreq, 2),
            "duration_seconds": round(total_duration, 2),
            "times": times.tolist(), "channels": channels_data,
            "total_channels": len(ch_names), "total_samples": n_samples,
        })
    except Exception as e:
        import traceback
        return {"success": False, "error": f"EEG 数据处理失败: {str(e)}",
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}
    finally:
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
        except Exception:
            pass


# =================================================================
# Debug waveform endpoint
# =================================================================

@app.post("/api/debug/waveform")
async def debug_waveform(request: Request, file: Optional[UploadFile] = File(None),
                          duration: float = Form(10.0)):
    # Require authentication
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return {"success": False, "error": "Authentication required"}
    token = auth_header.split(" ", 1)[1]
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "Auth module not available"}
    payload = verify_token(token)
    if not payload:
        return {"success": False, "error": "Invalid or expired token"}

    if file is None:
        return {"success": False, "error": "Provide 'file' (upload)"}

    saved = save_upload(file)
    if not saved.get("success"):
        return {"success": False, "error": saved.get("error", "Upload failed")}
    file_path = saved["path"]
    file_name = saved.get("file_name", "unknown")

    try:
        from analysis import fast_preview_window
        waveform = fast_preview_window(file_path, duration_sec=duration)
        return {"success": True, "file_name": file_name, **waveform}
    except Exception as e:
        import traceback
        return {"success": False, "error": str(e),
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}
    finally:
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
        except Exception:
            pass


# =================================================================
# Auth routes (保持不变)
# =================================================================

try:
    from auth import (
        create_user, authenticate_user, create_access_token, verify_token, get_user_by_id,
        generate_verification_code, verify_verification_code, update_password, update_email,
        delete_user, get_db,
        accept_terms, check_username_setup,
        get_user_by_phone, create_user_with_phone, authenticate_by_phone, update_phone,
    )
    AUTH_AVAILABLE = True
except Exception as _auth_e:
    AUTH_AVAILABLE = False
    AUTH_IMPORT_ERROR = str(_auth_e)

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

security = HTTPBearer()

# ── 简单数学验证码（替换 Cloudflare Turnstile）─────────────────
import random as _random, secrets as _secrets, time as _time_captcha

_CAPTCHA_STORE: Dict[str, dict] = {}  # qid -> {answer, created}

@app.post("/api/auth/captcha")
def captcha_generate():
    """生成数学验证码问题"""
    a, b = _random.randint(1, 20), _random.randint(1, 20)
    ops = ["+", "-", "×"]
    op = _random.choice(ops)
    if op == "+":
        result = a + b
        q = f"{a} + {b}"
    elif op == "-":
        result = a - b
        q = f"{a} - {b}"
    else:
        result = a * b
        q = f"{a} × {b}"
    qid = _secrets.token_hex(8)
    _CAPTCHA_STORE[qid] = {"answer": result, "created": _time_captcha.time()}
    # 清理超过 5 分钟的旧记录
    now = _time_captcha.time()
    for k in list(_CAPTCHA_STORE.keys()):
        if now - _CAPTCHA_STORE[k]["created"] > 300:
            del _CAPTCHA_STORE[k]
    return {"qid": qid, "question": q}

@app.post("/api/auth/captcha/verify")
def captcha_verify(qid: str = Form(...), answer: str = Form(...)):
    """验证数学验证码答案，成功返回 token"""
    record = _CAPTCHA_STORE.get(qid)
    if not record:
        return {"success": False, "error": "验证已过期，请重新获取"}
    now = _time_captcha.time()
    if now - record["created"] > 300:
        del _CAPTCHA_STORE[qid]
        return {"success": False, "error": "验证已过期，请重新获取"}
    try:
        if int(answer) == record["answer"]:
            del _CAPTCHA_STORE[qid]
            # 生成一个一次性验证 token（用于后端防重放）
            token = _secrets.token_hex(16)
            return {"success": True, "token": token}
    except ValueError:
        pass
    return {"success": False, "error": "答案错误"}

# ── Cloudflare Turnstile 人机验证（已弃用，保留兼容）─────────
# ── 自建人机验证（不依赖外部 CDN，中国大陆可用）──
# ── Cloudflare Turnstile 人机验证 ──
import urllib.request as _urllib_req

TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "")

def verify_turnstile(token: str) -> bool:
    """验证 Cloudflare Turnstile 令牌。无令牌直接失败；未配置密钥时放行（开发环境）。"""
    if not token:
        return False
    if not TURNSTILE_SECRET_KEY:
        return True
    try:
        data = _urllib_parse.urlencode({"secret": TURNSTILE_SECRET_KEY, "response": token}).encode()
        req = _urllib_req.Request(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with _urllib_req.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
        return bool(result.get("success"))
    except Exception:
        return False

@app.post("/api/auth/register")
def auth_register(username: str = Form(...), email: str = Form(...),
                  password: str = Form(...), code: str = Form(...),
                  cf_turnstile_response: str = Form("")):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": f"认证模块不可用: {AUTH_IMPORT_ERROR}"}
    # 先人机验证（不消耗验证码），再校验验证码，避免验证码被提前消耗导致人机验证重试失败
    if not verify_turnstile(cf_turnstile_response):
        return {"success": False, "needsCaptcha": True, "error": "请完成人机验证"}
    if not verify_registration_code(email, code):
        return {"success": False, "error": "验证码无效或已过期"}
    try:
        user = create_user(username, email, password)
        # 2026-10-18：移除「学校邀请码」功能（用户未要求过，当时是我自行加的；学校合作早已终止）。
        # 这里原本会在注册时按 invite_code 把用户挂到 organizations 表，现已不需要。
        token = create_access_token({"sub": str(user["id"]), "username": user["username"]})
        return {"success": True, "token": token, "user": {"id": user["id"], "username": user["username"],
                "email": user["email"], "phone": user.get("phone", ""),
                "avatar_url": user.get("avatar_url", ""), "avatar_color": user.get("avatar_color", "blue")}}
    except ValueError as e:
        return {"success": False, "error": str(e)}



@app.get("/api/orgs/my")
def org_my(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """查询当前用户所属学校"""
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        return {"success": False, "error": "登录凭证无效"}
    conn = _get_org_conn()
    row = conn.execute(
        "SELECT o.name, o.id FROM users u JOIN organizations o ON u.org_id = o.id WHERE u.id = ?",
        (int(payload["sub"]),),
    ).fetchone()
    conn.close()
    if row:
        return {"success": True, "org_id": row["id"], "org_name": row["name"]}
    return {"success": False, "org_id": None, "org_name": None}


def _get_org_conn():
    import sqlite3 as _sqlite3
    _base = os.path.dirname(os.path.abspath(__file__))
    conn = _sqlite3.connect(os.path.join(_base, "neuroaccess.db"), timeout=10)
    conn.row_factory = _sqlite3.Row
    return conn


@app.post("/api/auth/login")
def auth_login(username_or_email: str = Form(...), password: str = Form(...),
               cf_turnstile_response: str = Form("")):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": f"认证模块不可用: {AUTH_IMPORT_ERROR}"}
    # 先验证账号密码（不管 Turnstile）
    try:
        user = authenticate_user(username_or_email, password)
    except PermissionError as e:
        return {"success": False, "error": str(e)}
    if not user:
        return {"success": False, "error": "用户名或密码错误"}
    # 密码正确 → 需要人机验证
    if not verify_turnstile(cf_turnstile_response):
        return {"success": False, "needsCaptcha": True, "error": "请完成人机验证"}
    token = create_access_token({"sub": str(user["id"]), "username": user["username"]})
    terms_accepted = user.get("terms_accepted", 0)
    needs_username_setup = (user["username"] == "User" or user["username"].strip() == "")
    return {"success": True, "token": token, "terms_accepted": bool(terms_accepted),
            "needs_username_setup": needs_username_setup,
            "user": {"id": user["id"], "username": user["username"], "email": user["email"],
                     "phone": user.get("phone", ""), "avatar_url": user.get("avatar_url", ""),
                     "avatar_color": user.get("avatar_color", "blue")}}

@app.post("/api/auth/send-login-code")
def auth_send_login_code(email: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": f"认证模块不可用: {AUTH_IMPORT_ERROR}"}
    # 内存级防重：同一邮箱 3 秒内只发一次
    if not _check_code_rate_limit(f"login:{email}", 3):
        return {"success": False, "error": "操作过于频繁，请3秒后再试"}
    try:
        from auth import get_user_by_email
        user = get_user_by_email(email)
        if not user:
            return {"success": False, "error": "该邮箱未注册"}
        conn = get_db()
        try:
            has_active, remaining = _has_active_code(conn, email=email, purpose="login")
        finally:
            conn.close()
        if has_active:
            return {"success": False, "error": f"已有验证码，请等待{remaining}秒后再试"}
        code = generate_verification_code(email=email, purpose="login")
        email_sent = send_verification_email(email, code, purpose="login")
        return _code_result(email_sent, code, "Verification code sent")
    except Exception as e:
        return {"success": False, "error": str(e)}

@app.post("/api/auth/login-with-code")
def auth_login_with_code(email: str = Form(...), code: str = Form(...),
                         cf_turnstile_response: str = Form("")):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": f"认证模块不可用: {AUTH_IMPORT_ERROR}"}
    try:
        from auth import get_user_by_email
        # 先人机验证（不消耗验证码），再校验验证码，避免验证码被提前消耗导致人机验证重试失败
        if not verify_turnstile(cf_turnstile_response):
            return {"success": False, "needsCaptcha": True, "error": "请完成人机验证"}
        user = get_user_by_email(email)
        if not user:
            return {"success": False, "error": "账号不存在"}
        if not verify_verification_code(email=email, code=code, purpose="login"):
            return {"success": False, "error": "验证码无效或已过期"}
        token = create_access_token({"sub": str(user["id"]), "username": user["username"]})
        terms_accepted = user.get("terms_accepted", 0)
        needs_username_setup = (user["username"] == "User" or user["username"].strip() == "")
        return {"success": True, "token": token, "terms_accepted": bool(terms_accepted),
                "needs_username_setup": needs_username_setup,
                "user": {"id": user["id"], "username": user["username"], "email": user["email"],
                         "phone": user.get("phone", ""), "avatar_url": user.get("avatar_url", ""),
                         "avatar_color": user.get("avatar_color", "blue")}}
    except Exception as e:
        return {"success": False, "error": str(e)}

@app.get("/api/auth/me")
def auth_me(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user = get_user_by_id(int(payload["sub"]))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return {"success": True, "user": {"id": user["id"], "username": user["username"],
            "email": user["email"], "phone": user.get("phone", ""),
            "avatar_url": user.get("avatar_url", ""), "avatar_color": user.get("avatar_color", "blue"),
            "terms_accepted": user.get("terms_accepted", 0)}}

@app.post("/api/auth/logout")
def auth_logout():
    return {"success": True, "message": "Logged out"}

@app.post("/api/auth/accept-terms")
def auth_accept_terms(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    accepted = accept_terms(user_id)
    if accepted:
        return {"success": True, "message": "Terms accepted"}
    return {"success": False, "error": "Failed to accept terms"}

def send_verification_email(to_email: str, code: str, purpose: str = "password_change") -> str:
    """Send verification email. Returns 'sent' | 'not_configured' | 'failed'."""
    import os as _os, smtplib
    from email.mime.text import MIMEText
    from email.mime.multipart import MIMEMultipart
    smtp_host = _os.getenv("SMTP_HOST", "")
    smtp_port = int(_os.getenv("SMTP_PORT", "587"))
    smtp_username = _os.getenv("SMTP_USERNAME", "")
    smtp_password = _os.getenv("SMTP_PASSWORD", "")
    smtp_from = _os.getenv("SMTP_FROM", "neuroaccess2026@gmail.com")
    if purpose == "register":
        subject = "NeuroAccess - 注册验证码"
        html = f"""<html><body style="font-family:Arial,sans-serif"><h2 style="color:#3B82F6">NeuroAccess 注册验证码</h2><p>您的验证码是：</p><div style="background:#f0f9ff;border:2px solid #3B82F6;border-radius:8px;padding:20px;text-align:center;margin:20px 0"><span style="font-size:32px;font-weight:bold;color:#3B82F6;letter-spacing:8px">{code}</span></div><p>5分钟后过期。</p></body></html>"""
    elif purpose == "email_change":
        subject = "NeuroAccess - 邮箱变更验证码"
        html = f"""<html><body style="font-family:Arial,sans-serif"><h2 style="color:#3B82F6">NeuroAccess 邮箱变更验证码</h2><p>您的验证码是：</p><div style="background:#f0f9ff;border:2px solid #3B82F6;border-radius:8px;padding:20px;text-align:center;margin:20px 0"><span style="font-size:32px;font-weight:bold;color:#3B82F6;letter-spacing:8px">{code}</span></div><p>5分钟后过期。</p></body></html>"""
    elif purpose == "delete_account":
        subject = "NeuroAccess - 注销账号验证码"
        html = f"""<html><body style="font-family:Arial,sans-serif"><h2 style="color:#DC2626">NeuroAccess 注销账号验证码</h2><p>此操作不可撤销！您的验证码是：</p><div style="background:#fef2f2;border:2px solid #DC2626;border-radius:8px;padding:20px;text-align:center;margin:20px 0"><span style="font-size:32px;font-weight:bold;color:#DC2626;letter-spacing:8px">{code}</span></div><p>5分钟后过期。</p></body></html>"""
    else:
        subject = "NeuroAccess - 密码修改验证码"
        html = f"""<html><body style="font-family:Arial,sans-serif"><h2 style="color:#3B82F6">NeuroAccess 验证码</h2><p>您的验证码是：</p><div style="background:#f0f9ff;border:2px solid #3B82F6;border-radius:8px;padding:20px;text-align:center;margin:20px 0"><span style="font-size:32px;font-weight:bold;color:#3B82F6;letter-spacing:8px">{code}</span></div><p>5分钟后过期。</p></body></html>"""
    if os.getenv("DEBUG", "").lower() in ("1", "true", "yes"):
        print(f"[Email] SMTP: host={smtp_host!r} port={smtp_port} user={smtp_username!r}")
    if not (smtp_host and smtp_username and smtp_password):
        print("[Email] SMTP not configured (missing env)")
        return "not_configured"
    try:
        msg = MIMEMultipart()
        msg["From"] = smtp_from
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(html, "html", "utf-8"))
        server = smtplib.SMTP(smtp_host, smtp_port)
        server.starttls()
        server.login(smtp_username, smtp_password)
        server.sendmail(smtp_from, [to_email], msg.as_string())
        server.quit()
        print(f"[Email] SMTP success: {to_email}")
        return "sent"
    except Exception as e:
        print(f"[Email] SMTP failed: {e}")
        return "failed"

def _code_result(email_sent: str, code: str, sent_msg: str = "Verification code sent") -> dict:
    """统一构造「验证码」类响应，明确区分【已生成】与【已发送】两个事实。

    - success 恒为 True：验证码确实已生成并写入 verification_codes 表，
      用户可以拿它完成后续步骤（改密 / 换邮箱 / 注销 / 注册）。
    - email_sent 才是「邮件是否真的投递出去」的唯一真源：
      'sent' / 'not_configured'（SMTP 环境变量缺失）/ 'failed'（SMTP 报错）。
      前端必须读这个字段来决定提示文案，不能只看 success，
      否则 SMTP 故障时会骗用户「验证码已发送到你的邮箱」。
    - message 保留英文文案（兼容旧客户端）；dev_code 仅 DEBUG 下返回。
    """
    res = {"success": True, "expires_in": 300, "email_sent": email_sent}
    if email_sent == "sent":
        res["message"] = sent_msg
    else:
        res["message"] = (
            "Verification code (email not configured)"
            if email_sent == "not_configured"
            else "Verification code (email send failed, please retry)"
        )
        if os.getenv("DEBUG", "").lower() in ("1", "true", "yes"):
            res["dev_code"] = code
    return res

def _has_active_code(conn, user_id=None, email=None, purpose=None):
    from datetime import datetime as _dt, timezone as _tz
    try:
        if user_id:
            if purpose:
                row = conn.execute("SELECT created_at,expires_at FROM verification_codes WHERE user_id=? AND purpose=? AND used=0 ORDER BY created_at DESC LIMIT 1", (user_id, purpose)).fetchone()
            else:
                row = conn.execute("SELECT created_at,expires_at FROM verification_codes WHERE user_id=? AND used=0 ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
        else:
            if purpose:
                row = conn.execute("SELECT created_at,expires_at FROM verification_codes WHERE email=? AND purpose=? AND used=0 ORDER BY created_at DESC LIMIT 1", (email, purpose)).fetchone()
            else:
                row = conn.execute("SELECT created_at,expires_at FROM verification_codes WHERE email=? AND used=0 ORDER BY created_at DESC LIMIT 1", (email,)).fetchone()
        if not row or not row["created_at"]:
            return False, 0
        last_created = _dt.fromisoformat(row["created_at"])
        expires_at = _dt.fromisoformat(row["expires_at"])
        # SQLite CURRENT_TIMESTAMP 是 naive UTC；统一补 tzinfo 再与 aware now 比较，
        # 否则 aware - naive 抛 TypeError 被 except 吞掉 → 60 秒拦截永远失效
        if last_created.tzinfo is None:
            last_created = last_created.replace(tzinfo=_tz.utc)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=_tz.utc)
        now = _dt.now(_tz.utc)
        if now >= expires_at:
            return False, 0
        elapsed = (now - last_created).total_seconds()
        if elapsed < 60:
            return True, int(60 - elapsed)
        return False, 0
    except Exception:
        return False, 0

@app.post("/api/auth/register-verification-code")
def auth_register_verification_code(email: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    # 邮箱格式校验：与 /api/auth/send-email-change-code 保持一致。
    # 缺这一步时，形如 "a@@b" 的地址会拿到 success:true（假成功）、被写入一条永远收不到的验证码、
    # 并触发 60s 冷却；用户会一直停在「验证码已发送」却永远等不到邮件。
    import re
    if not re.match(r"^[^@]+@[^@]+\.[^@]+$", email):
        return {"success": False, "error": "邮箱格式无效"}
    # 内存级防重：同一邮箱 3 秒内只发一次
    if not _check_code_rate_limit(f"register:{email}", 3):
        return {"success": False, "error": "操作过于频繁，请3秒后再试"}
    # Single transaction with IMMEDIATE lock to prevent race condition
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        cur.execute("SELECT id FROM users WHERE email=?", (email,))
        if cur.fetchone():
            return {"success": False, "error": "邮箱已被注册"}
        # Rate limit check inside same transaction
        has_active, remaining = _has_active_code(conn, email=email, purpose="register")
        if has_active:
            return {"success": False, "error": f"已有验证码，请等待{remaining}秒后再试"}
        conn.commit()
    except Exception as e:
        conn.close()
        return {"success": False, "error": "数据库错误"}
    conn.close()
    try:
        code = generate_verification_code(email=email, purpose="register")
    except Exception as e:
        return {"success": False, "error": f"生成验证码失败: {e}"}
    email_sent = send_verification_email(email, code, purpose="register")
    return _code_result(email_sent, code, "Verification code sent")

def verify_registration_code(email: str, code: str) -> bool:
    return verify_verification_code(email=email, code=code, purpose="register")

@app.post("/api/auth/verification-code")
def auth_verification_code(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    # 内存级防重：同一用户 3 秒内只发一次
    if not _check_code_rate_limit(f"password_change:{user_id}", 3):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="操作过于频繁，请3秒后再试")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    conn = get_db()
    try:
        has_active, remaining = _has_active_code(conn, user_id=user_id, purpose="password_change")
    finally:
        conn.close()
    if has_active:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"已有验证码，请等待{remaining}秒后再试")
    conn = get_db()
    try:
        row = conn.execute("SELECT created_at FROM verification_codes WHERE user_id=? AND purpose=? AND used=0 ORDER BY created_at DESC LIMIT 1", (user_id, "password_change")).fetchone()
        if row and row["created_at"]:
            from datetime import datetime as _dt, timezone as _tz  # 2026-10-25 修复 NameError
            _last = _dt.fromisoformat(row["created_at"])
            if _last.tzinfo is None:
                _last = _last.replace(tzinfo=_tz.utc)
            elapsed = (_dt.now(_tz.utc) - _last).total_seconds()
            if elapsed < 60:
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"请等待{int(60-elapsed)}秒后再获取验证码")
    finally:
        conn.close()
    code = generate_verification_code(user_id, purpose="password_change")
    email_sent = send_verification_email(user["email"], code)
    return _code_result(email_sent, code, "Verification code sent")

@app.post("/api/auth/change-password")
def auth_change_password(credentials: HTTPAuthorizationCredentials = Depends(security), verification_code: str = Form(...), new_password: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    # 2026-11-19 用户要求：新密码不能与当前密码相同。
    # 放在「校验验证码」之前：这样被拒绝时不会消耗验证码，用户可直接改一个新密码再提交。
    # 注意：get_user_by_id 不返回 password_hash，必须直接查库，否则判断会被静默跳过。
    try:
        _conn = get_db()
        _row = _conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        _conn.close()
        _hash = _row["password_hash"] if _row else None
        if _hash:
            from auth import verify_password as _vp
            if _vp(new_password, _hash):
                return {"success": False, "error": "新密码不能与当前密码相同"}
    except Exception as _e:
        print("[change-password] same-password check failed:", _e)

    if not verify_verification_code(user_id=user_id, code=verification_code, purpose="password_change"):
        return {"success": False, "error": "验证码无效或已过期"}
    try:
        updated = update_password(user_id, new_password)
        if updated:
            return {"success": True, "message": "Password updated"}
        return {"success": False, "error": "密码更新失败"}
    except ValueError as e:
        return {"success": False, "error": str(e)}

@app.post("/api/auth/send-old-email-code")
def auth_send_old_email_code(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    # 内存级防重：同一用户 3 秒内只发一次
    if not _check_code_rate_limit(f"old_email_verify:{user_id}", 3):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="操作过于频繁，请3秒后再试")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    conn = get_db()
    try:
        has_active, remaining = _has_active_code(conn, user_id=user_id, purpose="old_email_verify")
    finally:
        conn.close()
    if has_active:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"已有验证码，请等待{remaining}秒后再试")
    code = generate_verification_code(user_id, purpose="old_email_verify")
    email_sent = send_verification_email(user["email"], code, purpose="old_email_verify")
    return _code_result(email_sent, code, "Verification code sent to current email")

@app.post("/api/auth/verify-old-email")
def auth_verify_old_email(credentials: HTTPAuthorizationCredentials = Depends(security), code: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    if not verify_verification_code(user_id=user_id, code=code, purpose="old_email_verify"):
        return {"success": False, "error": "验证码无效或已过期"}
    return {"success": True, "message": "Old email verified"}

@app.post("/api/auth/send-email-change-code")
def auth_send_email_change_code(credentials: HTTPAuthorizationCredentials = Depends(security), new_email: str = Form(...)):
    import re
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    # 内存级防重：同一用户 3 秒内只发一次
    if not _check_code_rate_limit(f"email_change:{user_id}", 3):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="操作过于频繁，请3秒后再试")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if not re.match(r"^[^@]+@[^@]+\.[^@]+$", new_email):
        return {"success": False, "error": "邮箱格式无效"}
    # 2026-11-19 用户要求：新邮箱不能与当前邮箱相同（不区分大小写）
    if user.get("email") and new_email.strip().lower() == str(user["email"]).strip().lower():
        return {"success": False, "error": "新邮箱不能与当前邮箱相同"}
    conn = get_db()
    try:
        existing = conn.execute("SELECT id FROM users WHERE email=?", (new_email,)).fetchone()
        if existing:
            conn.close(); return {"success": False, "error": "邮箱已被注册"}
        conn.close()
    except Exception:
        conn.close()
    conn = get_db()
    try:
        has_active, remaining = _has_active_code(conn, user_id=user_id)
    finally:
        conn.close()
    if has_active:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"已有验证码，请等待{remaining}秒后再试")
    conn = get_db()
    try:
        row = conn.execute("SELECT created_at FROM verification_codes WHERE user_id=? AND purpose=? AND used=0 ORDER BY created_at DESC LIMIT 1", (user_id, f"email_change:{new_email}")).fetchone()
        if row and row["created_at"]:
            from datetime import datetime as _dt, timezone as _tz  # 2026-10-25 修复 NameError
            _last = _dt.fromisoformat(row["created_at"])
            if _last.tzinfo is None:
                _last = _last.replace(tzinfo=_tz.utc)
            elapsed = (_dt.now(_tz.utc) - _last).total_seconds()
            if elapsed < 60:
                conn.close()
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"请等待{int(60-elapsed)}秒后再获取验证码")
        conn.close()
    except HTTPException:
        raise
    except Exception:
        conn.close()
    code = generate_verification_code(user_id, purpose=f"email_change:{new_email}")
    email_sent = send_verification_email(new_email, code, purpose="email_change")
    return _code_result(email_sent, code, "Verification code sent")

@app.post("/api/auth/confirm-email-change")
def auth_confirm_email_change(credentials: HTTPAuthorizationCredentials = Depends(security), verification_code: str = Form(...), new_email: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    if not verify_verification_code(user_id=user_id, code=verification_code, purpose=f"email_change:{new_email}"):
        return {"success": False, "error": "验证码无效或已过期"}
    _cur = get_user_by_id(user_id)
    if _cur and _cur.get("email") and new_email.strip().lower() == str(_cur["email"]).strip().lower():
        return {"success": False, "error": "新邮箱不能与当前邮箱相同"}
    updated = update_email(user_id, new_email)
    if updated:
        updated_user = get_user_by_id(user_id)
        return {"success": True, "message": "Email updated", "user": {"id": updated_user["id"], "username": updated_user["username"], "email": updated_user["email"], "avatar_url": updated_user.get("avatar_url", ""), "avatar_color": updated_user.get("avatar_color", "blue")}}
    return {"success": False, "error": "邮箱更新失败"}

@app.post("/api/auth/send-delete-account-code")
def auth_send_delete_account_code(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    # 内存级防重：同一用户 3 秒内只发一次
    if not _check_code_rate_limit(f"delete_account:{user_id}", 3):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="操作过于频繁，请3秒后再试")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    conn = get_db()
    try:
        has_active, remaining = _has_active_code(conn, user_id=user_id, purpose="delete_account")
    finally:
        conn.close()
    if has_active:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"已有验证码，请等待{remaining}秒后再试")
    conn = get_db()
    try:
        row = conn.execute("SELECT created_at FROM verification_codes WHERE user_id=? AND purpose=? AND used=0 ORDER BY created_at DESC LIMIT 1", (user_id, "delete_account")).fetchone()
        if row and row["created_at"]:
            from datetime import datetime as _dt, timezone as _tz  # 2026-10-25 修复 NameError
            _last = _dt.fromisoformat(row["created_at"])
            if _last.tzinfo is None:
                _last = _last.replace(tzinfo=_tz.utc)
            elapsed = (_dt.now(_tz.utc) - _last).total_seconds()
            if elapsed < 60:
                conn.close()
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=f"请等待{int(60-elapsed)}秒后再获取验证码")
        conn.close()
    except HTTPException:
        raise
    except Exception:
        conn.close()
    code = generate_verification_code(user_id, purpose="delete_account")
    email_sent = send_verification_email(user["email"], code, purpose="delete_account")
    return _code_result(email_sent, code, "Verification code sent")

@app.post("/api/auth/confirm-delete-account")
def auth_confirm_delete_account(credentials: HTTPAuthorizationCredentials = Depends(security), verification_code: str = Form(...)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    if not verify_verification_code(user_id=user_id, code=verification_code, purpose="delete_account"):
        return {"success": False, "error": "验证码无效或已过期"}
    deleted = delete_user(user_id)
    if deleted:
        return {"success": True, "message": "Account deleted"}
    return {"success": False, "error": "账号删除失败"}

@app.put("/api/auth/profile")
async def auth_update_profile(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    try:
        body = await request.json()
    except Exception:
        body = {}
    _raw_username = body.get("username", None)
    username = _raw_username.strip() if isinstance(_raw_username, str) else ""
    # 2026-12-01：显式提交了 username 但全是空白（"   "）→ 报错，不再静默返回成功
    if _raw_username is not None and username == "":
        return {"success": False, "error": "名字不能为空"}
    avatar_url = body.get("avatar_url", "").strip()
    avatar_color = body.get("avatar_color", "").strip()
    # 头像颜色白名单（与前端 src/app/account/page.tsx AVATAR_COLORS 保持一致）
    ALLOWED_AVATAR_COLORS = {"#EF4444", "#F97316", "#EAB308", "#22C55E", "#3B82F6", "#8B5CF6", "#EC4899", "#14B8A6"}
    # 兼容数据库旧默认值 'blue' → 归一化为色板蓝色，避免新用户无法保存资料
    if avatar_color == "blue":
        avatar_color = "#3B82F6"
    if username is not None and username != "":
        sys.path.insert(0, BASE_DIR)
        from auth import _visual_length, _is_unicode_letter_start, _has_special_symbol
        vlen = _visual_length(username)
        if vlen < 2 or vlen > 20:
            return {"success": False, "error": "名字长度必须在2-20个字符之间"}
        if not _is_unicode_letter_start(username):
            return {"success": False, "error": "名字开头必须是文字"}
        if _has_special_symbol(username):
            return {"success": False, "error": "名字不能包含特殊符号"}
        import re as _re
        if _re.search(r"\s{2,}", username):
            return {"success": False, "error": "名字中不能有连续空格"}
    if avatar_color and avatar_color not in ALLOWED_AVATAR_COLORS:
        return {"success": False, "error": "头像颜色无效"}
    conn = get_db()
    try:
        if username and username != user["username"]:
            existing = conn.execute("SELECT id FROM users WHERE username=? AND id!=?", (username, user_id)).fetchone()
            if existing:
                conn.close(); return {"success": False, "error": "该用户名已被占用，请换一个"}
            conn.execute("UPDATE users SET username=? WHERE id=?", (username, user_id))
        # 2026-11-27 修复：原来无条件把 avatar_url/avatar_color 写回（缺省为 ""），
        # 只改用户名/只传部分字段的调用会把已有头像和头像颜色清空（线上复现：
        # PUT {"username":"x"} 之后 avatar_color 从 #3B82F6 变成 ""）。
        # 改成「未提供则保持原值」。
        _keep_url = avatar_url if avatar_url else (user.get("avatar_url") or "")
        _keep_color = avatar_color if avatar_color else (user.get("avatar_color") or "")
        conn.execute("UPDATE users SET avatar_url=?, avatar_color=? WHERE id=?", (_keep_url, _keep_color, user_id))
        conn.commit()
    except Exception as e:
        conn.close(); return {"success": False, "error": str(e)}
    conn.close()
    updated_user = get_user_by_id(user_id)
    return {"success": True, "user": {"id": updated_user["id"], "username": updated_user["username"], "email": updated_user["email"], "phone": updated_user.get("phone", ""), "avatar_url": updated_user.get("avatar_url", ""), "avatar_color": updated_user.get("avatar_color", "blue")}}


# 2026-11-05（用户要求）：头像支持自定义图片上传。
# 存到前端 public/avatars/（Next 直接静态服务，无需额外挂载/改 nginx），
# 只接受 png/jpg/webp，≤2MB，用文件头魔数校验（不依赖 Pillow）。
AVATAR_PUBLIC_DIR = os.path.join(os.path.dirname(BASE_DIR), "public", "avatars")


@app.post("/api/account/avatar")
async def upload_avatar(file: UploadFile = File(...), credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not AUTH_AVAILABLE:
        return {"success": False, "error": "认证模块不可用"}
    payload = verify_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    user_id = int(payload["sub"])

    raw = await file.read()
    if not raw:
        return {"success": False, "error": "文件为空"}
    if len(raw) > 2 * 1024 * 1024:
        return {"success": False, "error": "图片不能超过 2MB"}

    # 魔数判定真实格式
    ext = ""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    elif raw[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        ext = "webp"
    if not ext:
        return {"success": False, "error": "仅支持 PNG / JPG / WEBP 图片"}

    try:
        os.makedirs(AVATAR_PUBLIC_DIR, exist_ok=True)
        import time as _time
        fname = f"u{user_id}_{int(_time.time())}.{ext}"
        with open(os.path.join(AVATAR_PUBLIC_DIR, fname), "wb") as f:
            f.write(raw)
        url_path = f"/avatars/{fname}"
        # 2026-11-05（用户要求）：上传只落盘并返回地址，**不自动入库** ——
        # 必须由用户点「保存」走 /api/auth/profile 才真正生效。
    except Exception as e:
        return {"success": False, "error": f"保存失败: {e}"}

    return {"success": True, "avatar_url": url_path}


# =================================================================
# Feedback
# =================================================================

@app.post("/api/feedback")
async def submit_feedback(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = body.get("name", "")
    email = body.get("email", "")
    type_ = body.get("type", "")
    message = body.get("message", "")
    rating = body.get("rating", "")
    # 2026-11-27：服务端补一道空内容校验（前端虽已禁用空提交，接口此前会静默入库空反馈）
    if not str(message or "").strip():
        return {"success": False, "error": "反馈内容不能为空"}
    # 限制字段长度，防 log 膨胀
    if len(message) > 2000:
        return {"success": False, "error": "反馈内容过长，请限制在 2000 字以内"}
    if len(name) > 100:
        return {"success": False, "error": "名字过长"}
    if len(email) > 200:
        return {"success": False, "error": "邮箱过长"}
    try:
        from datetime import datetime
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        email_body = f"""New Feedback Received\n\nTime: {ts}\nType: {type_}\nName: {name or 'Anonymous'}\nEmail: {email or 'Not provided'}\nRating: {rating or 'N/A'}\n\nMessage:\n{message}\n"""
        log_path = os.path.join(BASE_DIR, "feedback.log")
        with open(log_path, "a") as f2:
            f2.write("\n=== " + ts + " ===\n" + email_body + "\n")

        # ── 永久保存到数据库（feedback 表），不依赖易被清空的日志文件 ──
        user_id = None
        try:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                payload = verify_token(auth_header[7:].strip())
                if payload:
                    user_id = int(payload["sub"])
        except Exception:
            pass
        try:
            from auth import get_db
            conn = get_db()
            conn.execute(
                "INSERT INTO feedback (user_id, name, email, type, rating, message, created_at) VALUES (?,?,?,?,?,?,?)",
                (user_id, name, email, type_, rating, message, ts),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            # 数据库写入失败不阻塞反馈（日志已写），仅记录
            print(f"[feedback] DB save failed: {e}")

        return {"success": True, "message": "Feedback received"}
    except Exception as e:
        return {"success": False, "error": str(e)}


# =================================================================
# v2.1: 命名自定义预设（模拟器）——保存到账号，跨设备同步
# =================================================================

def _bearer_user_id(request: Request) -> int:
    """从 `Authorization: Bearer <jwt>` 解析并校验用户，返回 user_id。

    失败一律抛 401（与 reports 系列 `_report_user_id` 风格统一），
    不再用「HTTP 200 + success:false」这种软鉴权写法 —— 软鉴权会让
    调用方 / 网关 / 日志都无法区分「没登录」和「业务失败」。
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    payload = verify_token(auth_header[7:].strip())
    if not payload or "sub" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    try:
        return int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")


@app.get("/api/sim-presets")
async def get_sim_presets(request: Request):
    try:
        user_id = _bearer_user_id(request)
        conn = get_db()
        conn.execute("CREATE TABLE IF NOT EXISTS sim_presets (user_id INTEGER PRIMARY KEY, data TEXT)")
        row = conn.execute("SELECT data FROM sim_presets WHERE user_id=?", (user_id,)).fetchone()
        conn.close()
        try:
            presets = json.loads(row[0]) if row else []
        except Exception:
            presets = []
        if not isinstance(presets, list):
            presets = []
        return {"success": True, "presets": presets}
    except HTTPException:
        # 401 必须原样抛出：被下面的 except Exception 吞掉会退化成 HTTP 200
        raise
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.put("/api/sim-presets")
async def put_sim_presets(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    presets = body.get("presets", [])
    if not isinstance(presets, list):
        return {"success": False, "error": "Invalid presets"}
    # 数量与名称长度限制
    presets = [p for p in presets if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("params"), dict)]
    presets = presets[:50]
    for p in presets:
        p["name"] = p["name"][:20]
    try:
        user_id = _bearer_user_id(request)
        conn = get_db()
        conn.execute("CREATE TABLE IF NOT EXISTS sim_presets (user_id INTEGER PRIMARY KEY, data TEXT)")
        conn.execute(
            "INSERT INTO sim_presets (user_id, data) VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET data=excluded.data",
            (user_id, json.dumps(presets, ensure_ascii=False)),
        )
        conn.commit()
        conn.close()
        return {"success": True, "presets": presets}
    except HTTPException:
        # 401 必须原样抛出（见 GET 同名注释）
        raise
    except Exception as e:
        return {"success": False, "error": str(e)}


# =================================================================
# Survey API
# =================================================================

SURVEY_LOG = os.path.join(BASE_DIR, "survey.log")

@app.post("/api/survey/submit")
async def submit_survey(request: Request, credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        body = await request.json()
    except Exception:
        body = {}
    # 至少需要填写一道题目（q1~q6 之一有值），防止空表单被提交
    survey_fields = ['q1','q2','q3','q4','q5','q6']
    has_content = any(k in survey_fields and v for k, v in body.items())
    if not has_content:
        return {"success": False, "error": "请至少填写一道题目"}
    # 限制字段数量，防止恶意大 payload
    if len(body) > 20:
        return {"success": False, "error": "提交的字段过多"}
    for k in body:
        if len(str(body[k])) > 2000:
            return {"success": False, "error": f"字段 {k} 过长"}

    # 验证登录用户，每个账户只能填一次
    user_id = None
    if credentials and credentials.credentials:
        try:
            from auth import verify_token
            payload = verify_token(credentials.credentials)
            if payload:
                user_id = int(payload["sub"])
        except Exception:
            pass
    if not user_id:
        return {"success": False, "error": "请先登录后再填写问卷"}

    # 查 user 表是否已填过
    try:
        from auth import get_user_by_id
        u = get_user_by_id(user_id)
        if u and u.get("survey_completed"):
            return {"success": False, "error": "您已填写过问卷调查，每个账户只能填写一次"}
    except Exception:
        pass

    try:
        from datetime import datetime
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(SURVEY_LOG, "a") as f:
            f.write(json.dumps({"timestamp": ts, "user_id": user_id, **body}, ensure_ascii=False) + "\n")
        # 持久化到 survey_submissions 表（永久存储，替代易碎的纯文件日志）
        try:
            import sqlite3
            db_path = os.path.join(BASE_DIR, "neuroaccess.db")
            conn = sqlite3.connect(db_path, timeout=10)
            conn.execute(
                "INSERT INTO survey_submissions (user_id, data, created_at) VALUES (?,?,?)",
                (user_id, json.dumps(body, ensure_ascii=False), ts),
            )
            conn.execute("UPDATE users SET survey_completed = 1 WHERE id = ?", (user_id,))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[survey] DB save failed: {e}")
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}

@app.get("/api/survey/status")
async def get_survey_status(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials or not credentials.credentials:
        return {"success": False, "completed": False}
    try:
        from auth import verify_token, get_user_by_id
        payload = verify_token(credentials.credentials)
        if not payload: return {"success": False, "completed": False}
        uid = int(payload["sub"])
        u = get_user_by_id(uid)
        return {"success": True, "completed": bool(u and u.get("survey_completed"))}
    except Exception:
        return {"success": False, "completed": False}

@app.get("/api/survey/results")
async def get_survey_results(credentials: HTTPAuthorizationCredentials = Depends(security)):
    from auth import verify_token, get_user_by_id
    payload = verify_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    # 账号可能已在其它设备被注销；无状态 JWT 删除后依然有效，需校验用户仍存在
    if not get_user_by_id(int(payload["sub"])):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    if not os.path.exists(SURVEY_LOG):
        return {"success": True, "entries": [], "count": 0}
    try:
        entries = []
        with open(SURVEY_LOG, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        return {"success": True, "entries": entries, "count": len(entries)}
    except Exception as e:
        return {"success": False, "error": str(e)}


# =================================================================
# 服务端报告同步（跨设备） —— 分析报告随账号保存，任意设备/重新登录后可用
# =================================================================

def _report_user_id(credentials: HTTPAuthorizationCredentials) -> int:
    """从 Bearer token 解析并校验用户，返回 user_id；无效或已注销则抛 401。"""
    if not AUTH_AVAILABLE:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="认证模块不可用")
    payload = verify_token(credentials.credentials)
    if not payload or "sub" not in payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    try:
        uid = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效")
    if not get_user_by_id(uid):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在或已注销")
    return uid


@app.post("/api/reports/save")
async def api_save_report(report: Dict[str, Any], credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    _reports_list_cache_clear()
    try:
        rid = str(report.get("id") or "")
        if not rid:
            return {"success": False, "error": "Missing report id"}
        # ── 保存前用磁盘持久化缓存里的 AI 文案覆盖模板 ──
        # 用户常在前端轮询换入 AI 之前就保存 → 报告里仍是模板；
        # 这里直接从分析缓存取 AI 文案覆盖，确保保存的总是最新最好的版本。
        try:
            aid = (report.get("analysis") or {}).get("analysis_id")
            if aid:
                cached = _EXPLANATIONS_CACHE.get(aid)
                if cached is None:
                    _load_explanations_cache_from_disk()
                    cached = _EXPLANATIONS_CACHE.get(aid)
                if cached and cached.get("ready") and cached.get("explanations"):
                    cur_an = report.setdefault("analysis", {})
                    cur_expl = cur_an.setdefault("explanations", {})
                    for lang, tdict in (cached["explanations"] or {}).items():
                        target = cur_expl.setdefault(lang, {})
                        if isinstance(tdict, dict):
                            for tier, txt in tdict.items():
                                if isinstance(txt, str) and txt.strip():
                                    target[tier] = txt
        except Exception:
            pass
        # 2026-12-04：前端 localStorage 会把波形裁到 4000 点并丢弃 times，
        # 若同名文件在 preset_cache 里有更稠密的波形，保存时用它补全，
        # 避免报告越存越稀（历史上有 63ch/125s 只剩 530 点的记录）。
        try:
            _an = report.get("analysis") or {}
            _wp = _an.get("waveform_preview") or {}
            _chs = _wp.get("channels") or {}
            _names = list(_chs.keys())
            _npts = len(_chs.get(_names[0]) or []) if _names else 0
            _dur_s = float(_wp.get("duration_seconds") or 0) or 0
            _has_times = len(_wp.get("times") or []) >= 2
            _too_sparse = bool(_names) and _dur_s > 30 and (_npts / _dur_s) < 30
            if _names and (not _has_times or _too_sparse):
                _pw = _preset_wave_for(str(report.get("fileName") or ""), int(max(_dur_s, 1.0) * 30))
                if _pw:
                    _an["waveform_preview"] = _pw
                    report["analysis"] = _an
                    print(f"[SAVE] waveform restored from preset for {report.get('fileName')}", flush=True)
        except Exception as _we:
            print("[SAVE] waveform restore skipped:", _we, flush=True)

        conn = get_db()
        existing = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
        if existing:
            # 行已存在（/api/analyze 已落地全分辨率）→ 保留全分辨率波形，仅更新元数据并合并 explanations
            try:
                ex = _unpack_row(existing)
                inc_an = report.get("analysis") or {}
                if inc_an.get("explanations"):
                    ex.setdefault("analysis", {})["explanations"] = inc_an["explanations"]
                ex_wp = ((ex.get("analysis") or {}).get("waveform_preview") or {}).get("channels") or {}
                inc_wp = (inc_an.get("waveform_preview") or {}).get("channels") or {}
                ex_pts = len(next(iter(ex_wp.values()), [])) if ex_wp else 0
                inc_pts = len(next(iter(inc_wp.values()), [])) if inc_wp else 0
                if ex_pts >= inc_pts and ex_wp:
                    inc_an["waveform_preview"] = (ex["analysis"])["waveform_preview"]
                    report["analysis"] = inc_an
            except Exception:
                pass
            data_z, summary_json = pack_report(report)
            _aid = str(((report.get("analysis") or {}).get("analysis_id") or "")).strip()
            conn.execute(
                """UPDATE reports SET user_id=?, file_name=?, date=?, mode=?, quality=?, language=?, data='', data_z=?, summary=?, analysis_id=? WHERE id=?""",
                (uid, str(report.get("fileName", "")), str(report.get("date", "")),
                 str(report.get("mode", "Beginner")), float(report.get("quality", 0) or 0),
                 str(report.get("language", "zh")), data_z, summary_json, _aid or None, rid),
            )
        else:
            data_z, summary_json = pack_report(report)
            _aid = str(((report.get("analysis") or {}).get("analysis_id") or "")).strip()
            conn.execute(
                """INSERT INTO reports (id, user_id, file_name, date, mode, quality, language, data, data_z, summary, analysis_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, uid,
                 str(report.get("fileName", "")), str(report.get("date", "")),
                 str(report.get("mode", "Beginner")), float(report.get("quality", 0) or 0),
                 str(report.get("language", "zh")), "", data_z, summary_json, _aid or None),
            )
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


# 2026-11-21（流畅性）：报告列表按用户缓存 30 秒。
# 列表要把每份报告的整段 JSON 解析再裁剪，本机实测 0.6s；命中缓存后 <10ms。
_REPORTS_LIST_CACHE: Dict[str, Any] = {}
_REPORTS_LIST_TTL = 30.0


def _reports_list_cache_clear() -> None:
    _REPORTS_LIST_CACHE.clear()


@app.get("/api/reports/list")
def api_list_reports(credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    _cached = _REPORTS_LIST_CACHE.get(uid)
    if _cached and (_time.time() - _cached[0]) < _REPORTS_LIST_TTL:
        return _cached[1]
    try:
        conn = get_db()
        # 2026-11-27：列表只读 summary 列。此前 SELECT data 把每份报告整段 JSON
        # （含全分辨率波形，42 份 838MB）读入内存，2GB 机器直接 OOM。
        # summary 是写入时预生成的轻量摘要，毫秒级返回。
        rows = conn.execute(
            "SELECT id, summary FROM reports WHERE user_id=? ORDER BY created_at DESC", (uid,)
        ).fetchall()
        reports = []
        for r in rows:
            sm = r["summary"]
            if sm:
                try:
                    reports.append(json.loads(sm))
                    continue
                except Exception:
                    pass
            # 旧行没有 summary → 单行回退（逐行读，不整表读）
            one = conn.execute("SELECT * FROM reports WHERE id=?", (r["id"],)).fetchone()
            if not one:
                continue
            try:
                reports.append(report_summary(_unpack_row(one)))
            except Exception:
                continue
        payload = {"success": True, "reports": reports}
        _REPORTS_LIST_CACHE[uid] = (_time.time(), payload)
        return payload
    except Exception as e:
        return {"success": False, "error": str(e)}


def _localize_report_artifacts(report: Dict[str, Any], lang: str) -> None:
    """Ensure stored artifact descriptions match the report language."""
    targets = []
    analysis = report.get("analysis") or {}
    sq = analysis.get("signal_quality") or analysis.get("signalQuality") or {}
    if isinstance(sq, dict) and isinstance(sq.get("possible_artifacts"), list):
        targets.append(sq["possible_artifacts"])
    if isinstance(analysis.get("possible_artifacts"), list):
        targets.append(analysis["possible_artifacts"])
    for arr in targets:
        for i, text in enumerate(arr):
            arr[i] = i18n.localize_artifact_text(text, lang)


_REPORT_GET_CACHE = {}
_REPORT_GET_TTL = 120.0


@app.post("/api/reports/get")
async def api_get_report(body: Dict[str, Any], credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    try:
        rid = str(body.get("id") or "")
        _ck = f"{uid}:{rid}:{'light' if body.get('light', True) else 'full'}"
        _hit = _REPORT_GET_CACHE.get(_ck)
        if _hit and (_time.time() - _hit[0]) < _REPORT_GET_TTL:
            return _hit[1]
        if not rid:
            return {"success": False, "error": "Missing report id"}
        conn = get_db()
        row = conn.execute(
            "SELECT * FROM reports WHERE id=? AND user_id=?", (rid, uid)
        ).fetchone()
        if not row:
            return {"success": False, "error": "Report not found"}
        report = _unpack_row(row)
        lang = normalize_language(report.get("language", "zh"))
        _localize_report_artifacts(report, lang)
        # 2026-11-09（性能修复）：不再随报告下发稠密波形。
        # 单份报告 11MB+（waveform_preview 5.5MB），经 CDN 传输常常几十秒甚至超时，
        # 前端于是长期转圈（用户反馈「报告打不开」）。波形改由 /api/waveform-data
        # 按 10 秒窗口 + 通道分页获取（ReportEEGChart 已支持，零前端改动）。
        # 需要完整数据的旧客户端可传 light=false。
        if body.get("light", True):
            a = report.get("analysis") or {}
            wp = a.get("waveform_preview") or {}
            chs = wp.get("channels") or {}
            if chs:
                ts = wp.get("times") or []
                a["waveform_preview"] = {
                    "channel_names": wp.get("channel_names") or list(chs.keys()),
                    "sampling_rate": wp.get("sampling_rate"),
                    "duration_seconds": wp.get("duration_seconds"),
                    "times": [ts[0], ts[-1]] if len(ts) >= 2 else [],
                    "channels": {},
                    "wpSchema": wp.get("wpSchema", 2),
                    "light": True,
                }
            # 2026-11-21（流畅性）：band_waveforms 每频段 2500 点 ×6，单份 270KB，
            # 占详情响应的 83%。这里降到每段最多 150 点 —— 频段迷你图肉眼无差，
            # 体积降约 94%，跨境打开从 3.5 秒级降到 1 秒级。
            bw = a.get("band_waveforms")
            if isinstance(bw, dict) and bw:
                def _ds(seq, target=150):
                    if not isinstance(seq, list):
                        return seq
                    n = len(seq)
                    if n <= target:
                        return seq
                    step = n / float(target)
                    return [seq[min(n - 1, int(i * step))] for i in range(target)]
                a["band_waveforms"] = {k: _ds(v) for k, v in bw.items()}
            a["_waveform_paged"] = True
            report["analysis"] = a
            # eegData 是原始采样数组的整份副本（本例 5.6MB），前端从未读取
            # （ReportEEGChart 只声明了该 prop，报告页也从不传）⇒ 直接不下发。
            report.pop("eegData", None)
        _out = {"success": True, "report": report}
        _REPORT_GET_CACHE[_ck] = (_time.time(), _out)
        return _out
    except Exception as e:
        return {"success": False, "error": str(e)}



# ── 2026-11-21：按需补齐报告解释的其它语言（切语言时才翻译，翻完写回 DB）──
_EXPLAIN_LANG_NAMES = {"zh": "Chinese", "en": "English", "de": "German", "ja": "Japanese", "es": "Spanish"}


def _translate_explanations(src: Dict[str, str], lang: str) -> Dict[str, str]:
    """把 en 层三层解释翻译成目标语言。失败时抛异常，由调用方兜底。"""
    import urllib.request as _u
    name = _EXPLAIN_LANG_NAMES.get(lang, "English")
    payload = {k: (src.get(k) or "") for k in ("beginner", "student", "research")}
    prompt = (
        f"Translate these EEG report explanations into {name}. Keep the three levels in increasing depth "
        "(beginner < student < research). Preserve numbers, units and channel names exactly. Add nothing. "
        'Return ONLY JSON: {"beginner":"...","student":"...","research":"..."}.\n\n'
        + json.dumps(payload, ensure_ascii=False)
    )
    body = {
        "model": os.getenv("OPENROUTER_MODEL", "deepseek/deepseek-v4-flash"),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "reasoning": {"enabled": False},
    }
    req = _u.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {os.getenv('OPENROUTER_API_KEY','')}", "Content-Type": "application/json"},
    )
    with _u.urlopen(req, timeout=90) as r:
        d = json.loads(r.read().decode())
    txt = (d["choices"][0]["message"]["content"] or "").strip()
    txt = re.sub(r"^```(json)?|```$", "", txt, flags=re.M).strip()
    out = json.loads(txt)
    return {k: str(out.get(k, "")).strip() for k in ("beginner", "student", "research")}




# ── 2026-11-25：按需翻译限流（防止刷 LLM 调用）──────────────
_EXPLAIN_HITS: Dict[str, list] = {}
_EXPLAIN_PER_MIN = 3
_EXPLAIN_PER_DAY = 50


def _explain_rate_ok(uid: str):
    """返回 (是否允许, 提示语)。每用户 3 次/分钟、50 次/天。"""
    import time as _t
    now = _t.time()
    hits = [h for h in _EXPLAIN_HITS.get(uid, []) if now - h < 86400]
    if sum(1 for h in hits if now - h < 60) >= _EXPLAIN_PER_MIN:
        _EXPLAIN_HITS[uid] = hits
        return False, "翻译请求过于频繁，请 1 分钟后再试"
    if len(hits) >= _EXPLAIN_PER_DAY:
        _EXPLAIN_HITS[uid] = hits
        return False, "今日翻译次数已达上限（50 次）"
    hits.append(now)
    _EXPLAIN_HITS[uid] = hits
    return True, ""

@app.post("/api/reports/explain")
async def api_report_explain(body: Dict[str, Any], credentials: HTTPAuthorizationCredentials = Depends(security)):
    """按需返回指定语言的解释层；缺层时用 en 层翻译一次并写回数据库。"""
    uid = _report_user_id(credentials)
    rid = str(body.get("id") or "")
    lang = normalize_language(str(body.get("lang") or "en"))
    if not rid:
        return {"success": False, "error": "Missing report id"}
    _ok, _msg = _explain_rate_ok(str(uid))
    if not _ok:
        return {"success": False, "error": _msg, "rateLimited": True}
    try:
        conn = get_db()
        row = conn.execute("SELECT * FROM reports WHERE id=? AND user_id=?", (rid, uid)).fetchone()
        if not row:
            return {"success": False, "error": "Report not found"}
        rep = _unpack_row(row)
        an = rep.get("analysis") or {}
        ex = an.get("explanations") or {}
        if not isinstance(ex, dict) or "beginner" in ex:
            return {"success": False, "error": "No explanations"}
        src = ex.get("en") or ex.get("zh") or {}
        if not src:
            return {"success": False, "error": "No source layer"}
        layer = ex.get(lang) or {}
        src_beginner = (src.get("beginner") or "").strip()
        # 已有且不是「英文伪装」→ 直接返回
        if layer.get("beginner") and layer["beginner"].strip() != src_beginner:
            return {"success": True, "layer": layer, "cached": True}
        translated = _translate_explanations(src, lang)
        if not translated.get("beginner"):
            return {"success": False, "error": "Translation empty"}
        ex[lang] = translated
        an["explanations"] = ex
        rep["analysis"] = an
        _dz2, _sm2 = pack_report(rep)
        conn.execute("UPDATE reports SET data='', data_z=?, summary=? WHERE id=?", (_dz2, _sm2, rid))
        conn.commit()
        _reports_list_cache_clear()
        return {"success": True, "layer": translated, "cached": False}
    except Exception as e:
        return {"success": False, "error": str(e)[:200]}

# ══════════════════════════════════════════════════════════════
# 收藏（2026-11-27）：从 localStorage 迁到服务端，换设备/清缓存不再丢
# ══════════════════════════════════════════════════════════════
@app.get("/api/favorites")
def api_list_favorites(credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    try:
        conn = get_db()
        rows = conn.execute(
            "SELECT report_id FROM report_favorites WHERE user_id=? ORDER BY created_at DESC",
            (uid,),
        ).fetchall()
        conn.close()
        return {"success": True, "ids": [r["report_id"] for r in rows]}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/favorites/toggle")
def api_toggle_favorite(body: Dict[str, Any], credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    try:
        rid = str(body.get("id") or "").strip()
        if not rid:
            return {"success": False, "error": "Missing report id"}
        conn = get_db()
        existed = conn.execute(
            "SELECT 1 FROM report_favorites WHERE user_id=? AND report_id=?", (uid, rid)
        ).fetchone()
        if existed:
            conn.execute("DELETE FROM report_favorites WHERE user_id=? AND report_id=?", (uid, rid))
            favorited = False
        else:
            conn.execute(
                "INSERT OR IGNORE INTO report_favorites (user_id, report_id) VALUES (?,?)", (uid, rid)
            )
            favorited = True
        conn.commit()
        rows = conn.execute(
            "SELECT report_id FROM report_favorites WHERE user_id=? ORDER BY created_at DESC", (uid,)
        ).fetchall()
        conn.close()
        return {"success": True, "favorited": favorited, "ids": [r["report_id"] for r in rows]}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/reports/delete")
async def api_delete_report(body: Dict[str, Any], credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    _reports_list_cache_clear()
    try:
        rid = str(body.get("id") or "")
        if not rid:
            return {"success": False, "error": "Missing report id"}
        conn = get_db()
        conn.execute("DELETE FROM reports WHERE id=? AND user_id=?", (rid, uid))
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/reports/delete-all")
async def api_delete_all_reports(credentials: HTTPAuthorizationCredentials = Depends(security)):
    uid = _report_user_id(credentials)
    try:
        conn = get_db()
        conn.execute("DELETE FROM reports WHERE user_id=?", (uid,))
        conn.commit()
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


# =================================================================
# EEG Simulator
# =================================================================

try:
    from eeg_simulator import generate_synthetic_eeg, get_preset_states
    EEG_SIMULATOR_AVAILABLE = True
except Exception as _sim_e:
    EEG_SIMULATOR_AVAILABLE = False
    EEG_SIMULATOR_ERROR = str(_sim_e)


# =================================================================
# 波形图像端点：返回纯 SVG，前端用 <img> 直接加载，绕过 React canvas
# =================================================================

def _wave_report_access_ok(request: Request, rid: str) -> bool:
    """波形接口鉴权：guest 报告（游客本地分析，ID 不可枚举）放行；
    其余报告必须带有效 Bearer 令牌，且报告属于该用户。
    2026-12-01：此前 /api/waveform-data 与 /api/waveform-image 完全无鉴权，
    任何知道报告 ID 的人都能下载原始 EEG 波形（健康数据）——补上归属校验。
    """
    if not rid:
        return False
    if rid.startswith("guest-"):
        return True
    auth = request.headers.get("authorization") or ""
    # 2026-12-11：浏览器 <img> 无法携带 Authorization 头，允许 ?token= 传入（同 no-store，不落缓存）。
    if not auth.lower().startswith("bearer "):
        _qt = (request.query_params.get("token") or "").strip()
        if _qt:
            auth = f"Bearer {_qt}"
    if not auth.lower().startswith("bearer "):
        return False
    token = auth.split(" ", 1)[1].strip()
    try:
        from auth import verify_token, get_db
        payload = verify_token(token)
        if not payload:
            return False
        uid = int(payload["sub"])
        conn = get_db()
        row = conn.execute("SELECT 1 FROM reports WHERE id=? AND user_id=?", (rid, uid)).fetchone()
        conn.close()
        return bool(row)
    except Exception:
        return False


# =================================================================
# 稠密波形兜底（2026-12-04）
# 背景：DB 里部分报告的 waveform_preview 被压到每通道 ~530 点（整段 125s 仅 4 点/秒），
#       而 times 仍是 5291 点 —— 两者长度不一致，前端按 times 索引切通道 ⇒
#       第 1 页把整段 100 秒压进 10 秒显示（看着像慢漂移、每通道雷同），
#       第 3 页起索引越界 ⇒ 空白。
# 做法：① 同名 EDF 在 preset_cache/ 里有稠密版（5291 点）⇒ 直接替换；
#       ② times 与通道点数不一致时按通道点数重建等长时间轴；
#       ③ 切窗一律按点数比例，不再用 times 索引。
# =================================================================
_PRESET_WAVE_INDEX = None
_PRESET_WAVE_CACHE: Dict[str, Any] = {}


def _preset_wave_index() -> Dict[str, list]:
    global _PRESET_WAVE_INDEX
    if _PRESET_WAVE_INDEX is not None:
        return _PRESET_WAVE_INDEX
    idx: Dict[str, list] = {}
    d = os.path.join(BASE_DIR, "preset_cache")
    try:
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            path = os.path.join(d, fn)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    j = json.load(f)
            except Exception:
                continue
            name = str(j.get("file_name") or "").strip()
            wp = ((j.get("analysis") or j).get("waveform_preview") or {})
            chs = wp.get("channels") or {}
            if not name or not chs:
                continue
            pts = len(next(iter(chs.values()), []) or [])
            if pts >= 2:
                idx.setdefault(name, []).append((pts, path))
    except Exception as e:
        print("[WAVE] preset index failed:", e, flush=True)
    _PRESET_WAVE_INDEX = idx
    return idx


def _preset_wave_for(file_name: str, min_pts: int):
    """按文件名取 preset_cache 里点数最充足的 waveform_preview。"""
    if not file_name:
        return None
    cands = _preset_wave_index().get(file_name) or []
    best = None
    for pts, path in cands:
        if pts >= min_pts and (best is None or pts > best[0]):
            best = (pts, path)
    if not best:
        return None
    path = best[1]
    hit = _PRESET_WAVE_CACHE.get(path)
    if hit is not None:
        return hit
    try:
        with open(path, "r", encoding="utf-8") as f:
            j = json.load(f)
        wp = ((j.get("analysis") or j).get("waveform_preview") or {})
    except Exception:
        return None
    if not (wp.get("channels") and wp.get("times")):
        return None
    if len(_PRESET_WAVE_CACHE) >= 4:
        _PRESET_WAVE_CACHE.clear()
    _PRESET_WAVE_CACHE[path] = wp
    return wp


@app.get("/api/waveform-data")
def waveform_data(request: Request, rid: str = "", page: int = 0, ch0: int = 0, nch: int = 0):
    """返回指定窗口的**原始波形数据**（JSON），供前端 buildWaveformSvg 自绘。

    2026-10-18：用户要求「报告里的图要和我发来的样例完全一样的渲染效果」。
    系统里有两套渲染器（前端 buildWaveformSvg / 后端 gen_waveform_svg），长得不一样。
    这里把 DB 里的原始波形按窗口吐给前端，让它用**同一套前端渲染器**画 ——
    效果与自造样例逐像素一致。数据仍是分析时按全采样率落库的那份。
    """
    if not rid:
        return {"success": False, "error": "Missing report ID"}
    if not _wave_report_access_ok(request, rid):
        return {"success": False, "error": "Report not found"}
    try:
        # 2026-10-19：游客报告不落库，前端 rid = "guest-<analysis_id>"（GuestResultView
        # 既有命名）⇒ 查进程内稠密缓存；miss 时返回失败，前端自动回退本地稀疏渲染。
        # 登录用户 rid = 真实报告 ID，走 DB（原有路径不变）。
        if rid.startswith("guest-"):
            gw = _get_guest_wave(rid[len("guest-"):])
            if gw is None:
                return {"success": False, "error": "Report not found"}
            d = {"analysis": {"waveform_preview": gw}}
        else:
            from auth import get_db
            conn = get_db()
            row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
            conn.close()
            if not row:
                return {"success": False, "error": "Report not found"}
            d = _unpack_row(row)
        wp = (d.get("analysis") or {}).get("waveform_preview") or {}
        chs = wp.get("channels") or {}
        times = wp.get("times") or []
        names = list(chs.keys())
        if not names or len(times) < 2:
            return {"success": False, "error": "No waveform data"}

        npts = len(chs[names[0]] or [])
        dur0 = max(float(times[-1]) - float(times[0]), 1e-9)
        # ① 数据过稀（如 63ch/125s 只剩 530 点 = 4 点/秒）⇒ 用同名文件在 preset_cache
        #    里的稠密波形替换；找不到才按现有数据渲染。
        if npts >= 2 and dur0 > 30 and (npts / dur0) < 30:
            _pw = _preset_wave_for(str(d.get("fileName") or ""), int(dur0 * 30))
            if _pw:
                _pchs = _pw.get("channels") or {}
                _pt = _pw.get("times") or []
                if _pchs and len(_pt) >= 2:
                    wp, chs, times = _pw, _pchs, _pt
                    names = list(chs.keys())
                    npts = len(chs[names[0]] or [])
                    dur0 = max(float(times[-1]) - float(times[0]), 1e-9)
        # ② times 与通道点数不等长 ⇒ 按通道点数重建等长时间轴（否则切片错位）
        if npts >= 2 and len(times) != npts:
            _dur = float(wp.get("duration_seconds") or 0) or dur0
            times = [round(_dur * (i / float(npts - 1)), 6) for i in range(npts)]

        c0 = max(0, min(int(ch0 or 0), len(names) - 1))
        want_n = int(nch or 0) or len(names)
        sel = names[c0:c0 + want_n] or names

        t0_all = float(times[0])
        dur_all = max(float(times[-1]) - t0_all, 1e-9)
        if dur_all > 30 and page >= 0:
            total_pages = max(1, int(math.ceil(dur_all / 10.0)))
            page = max(0, min(int(page), total_pages - 1))
            # ③ 按点数比例切窗（times 已与通道等长；不再用 bisect 索引 times）
            i0 = int(round(page * npts / float(total_pages)))
            i1 = int(round((page + 1) * npts / float(total_pages)))
            i0 = max(0, min(i0, npts - 1))
            i1 = max(i0 + 1, min(i1, npts))
        else:
            i0, i1 = 0, npts

        _tt = [float(t) for t in times[i0:i1]]
        _cc = {c: [float(v) for v in chs[c][i0:i1]] for c in sel}
        if len(_tt) >= 4 and _tt[0] == _tt[1]:
            _tt = _tt[0::2]
            for _c in list(_cc.keys()):
                _v = _cc[_c]
                _cc[_c] = [(a + b) / 2.0 for a, b in zip(_v[0::2], _v[1::2])]
        return {
            "success": True,
            "times": _tt,
            "channels": _cc,
            "channelNames": sel,
            "totalChannels": len(names),
            "samplingRate": wp.get("sampling_rate"),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


# =================================================================
# EEG 窗口数据端点（2026-11-18）
# 目的：给前端 Canvas 波形查看器提供**真实采样值**（不平滑、不插值）。
# 来源：
#   - case_id=c1..c10 → 磁盘真实 EDF（cases/），MNE 按原生采样率读取；
#   - rid=<报告ID>     → 报告已存的 waveform_preview（真实采样值的降采样副本）。
# 传输：float32 小端二进制（[nch][npts]），元信息放在 base64 的 X-EEG-Meta 头。
# =================================================================
_EEG_WIN_CACHE: Dict[str, Dict[str, Any]] = {}
_EEG_WIN_ORDER: List[str] = []
_EEG_WIN_BUDGET = 160 * 1024 * 1024
_EEG_WIN_LOCK = threading.Lock()


def _eeg_win_cache_put(key: str, obj: Dict[str, Any]) -> None:
    with _EEG_WIN_LOCK:
        if key not in _EEG_WIN_CACHE:
            _EEG_WIN_ORDER.append(key)
        _EEG_WIN_CACHE[key] = obj
        total = sum(v.get("nbytes", 0) for v in _EEG_WIN_CACHE.values())
        while total > _EEG_WIN_BUDGET and _EEG_WIN_ORDER:
            old = _EEG_WIN_ORDER.pop(0)
            if old == key:
                continue
            drop = _EEG_WIN_CACHE.pop(old, None)
            if drop:
                total -= drop.get("nbytes", 0)


def _eeg_load_case(case_id: str) -> Optional[Dict[str, Any]]:
    """读取真实 EDF（磁盘文件），返回 µV 矩阵，按案例缓存。"""
    meta = CASE_REGISTRY.get(case_id)
    if not meta:
        return None
    key = "case:" + case_id
    with _EEG_WIN_LOCK:
        hit = _EEG_WIN_CACHE.get(key)
    if hit is not None:
        return hit
    path = os.path.join(CASES_DIR, meta["file"])
    if not os.path.exists(path):
        return None
    import mne
    raw = mne.io.read_raw_edf(path, preload=True, verbose="ERROR")
    data = raw.get_data() * 1e6  # V → µV（EDF 原始物理量）
    obj = {
        "data": data.astype(np.float32),
        "channels": list(raw.ch_names),
        "fs": float(raw.info["sfreq"]),
        "t0": 0.0,
        "source": "edf",
        "nbytes": int(data.nbytes),
    }
    _eeg_win_cache_put(key, obj)
    return obj


def _eeg_load_report(rid: str) -> Optional[Dict[str, Any]]:
    """读取报告保存的 waveform_preview（真实采样值的降采样副本）。"""
    key = "report:" + rid
    with _EEG_WIN_LOCK:
        hit = _EEG_WIN_CACHE.get(key)
    if hit is not None:
        return hit
    from auth import get_db
    conn = get_db()
    row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
    conn.close()
    if not row:
        return None
    d = _unpack_row(row)
    wp = (d.get("analysis") or {}).get("waveform_preview") or {}
    chs = wp.get("channels") or {}
    times = wp.get("times") or []
    names = list(chs.keys())
    if not names or len(times) < 2:
        return None
    mat = np.array([chs[c] for c in names], dtype=np.float32)
    # 2026-11-18 修复：预览数据可能是降采样过的（例如声明 250Hz，实际 150Hz）。
    # 时间轴必须用**真实点间距**换算，否则窗口长度与时间刻度都会错位。
    declared = float(wp.get("sampling_rate") or 0)
    eff = 1.0 / max(times[1] - times[0], 1e-9) if len(times) > 1 else declared
    fs = eff if eff > 0 else (declared or 128.0)
    obj = {
        "data": mat,
        "channels": names,
        "fs": fs,
        "t0": float(times[0]),
        "source": "preview" if abs(fs - declared) < 0.5 else "preview-downsampled",
        "native_fs": declared or fs,
        "nbytes": int(mat.nbytes),
    }
    _eeg_win_cache_put(key, obj)
    return obj


@app.get("/api/eeg/info")
def eeg_info(rid: str = "", case_id: str = "",
             credentials: HTTPAuthorizationCredentials = Depends(security)):
    """返回通道清单与时长（不含采样点），供前端规划按需取通道。"""
    try:
        if not rid and not case_id:
            return {"success": False, "error": "Missing rid or case_id"}
        if case_id:
            src = _eeg_load_case(case_id)
        else:
            uid = _report_user_id(credentials)
            from auth import get_db
            conn = get_db()
            own = conn.execute("SELECT 1 FROM reports WHERE id=? AND user_id=?", (rid, uid)).fetchone()
            conn.close()
            if not own:
                return {"success": False, "error": "Report not found"}
            src = _eeg_load_report(rid)
        if src is None:
            return {"success": False, "error": "No waveform data"}
        total = src["data"].shape[1] / src["fs"] if src["fs"] > 0 else 0
        return {
            "success": True,
            "channels": src["channels"],
            "fs": src["fs"],
            "totalSeconds": total,
            "source": src["source"],
            "unit": "uV",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/eeg/window")
def eeg_window(rid: str = "", case_id: str = "", start: float = 0.0, dur: float = 10.0,
               ch0: int = 0, nch: int = 0, chs: str = "",
               credentials: HTTPAuthorizationCredentials = Depends(security)):
    """返回指定时间窗的真实采样值（float32 二进制），供 Canvas 渲染。"""
    try:
        import base64
        if not rid and not case_id:
            return {"success": False, "error": "Missing rid or case_id"}

        src = None
        if case_id:
            src = _eeg_load_case(case_id)
        else:
            uid = _report_user_id(credentials)
            from auth import get_db
            conn = get_db()
            own = conn.execute("SELECT 1 FROM reports WHERE id=? AND user_id=?", (rid, uid)).fetchone()
            conn.close()
            if not own:
                return {"success": False, "error": "Report not found"}
            src = _eeg_load_report(rid)
        if src is None:
            return {"success": False, "error": "No waveform data"}

        data = src["data"]
        names = src["channels"]
        fs = src["fs"]
        t0 = src["t0"]
        total_n = int(data.shape[1])
        total_sec = total_n / fs if fs > 0 else 0.0

        dur = max(0.05, min(float(dur or 10.0), 120.0))
        start = max(0.0, min(float(start or 0.0), max(total_sec - 0.05, 0.0)))
        i0 = int(round(start * fs))
        i1 = int(round(min(start + dur, total_sec) * fs))
        i0 = max(0, min(i0, total_n - 2))
        i1 = max(i0 + 2, min(i1, total_n))

        idx = None
        if chs:
            try:
                idx = [int(x) for x in chs.split(",") if x.strip() != ""]
                idx = [i for i in idx if 0 <= i < len(names)]
            except Exception:
                idx = None
        if idx:
            c0 = idx[0]
            sel = [names[i] for i in idx]
            sub = np.ascontiguousarray(data[idx, i0:i1], dtype=np.float32)
        else:
            c0 = max(0, min(int(ch0 or 0), len(names) - 1))
            want = int(nch or 0) or len(names)
            sel = names[c0:c0 + want] or names
            sub = np.ascontiguousarray(data[c0:c0 + len(sel), i0:i1], dtype=np.float32)

        meta = {
            "channels": sel,
            "allChannels": names,
            "ch0": c0,
            "fs": fs,
            "start": t0 + i0 / fs,
            "dur": (i1 - i0) / fs,
            "npts": int(sub.shape[1]),
            "totalSeconds": total_sec,
            "source": src["source"],
            "nativeFs": src.get("native_fs", fs),
            "declaredFs": src.get("native_fs", fs),
            "effectiveFs": fs,
            "unit": "uV",
        }
        hdr = base64.b64encode(json.dumps(meta, ensure_ascii=False).encode("utf-8")).decode("ascii")
        return Response(
            content=sub.tobytes(order="C"),
            media_type="application/octet-stream",
            headers={
                "X-EEG-Meta": hdr,
                "Cache-Control": "no-store",
                "Access-Control-Expose-Headers": "X-EEG-Meta",
            },
        )
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/waveform-image")
def waveform_image(request: Request, rid: str = "", page: int = 0, ch0: int = 0, nch: int = 0):
    """根据报告ID返回波形SVG图像
    page: 0-based 页号，每屏 10 秒
    ch0/nch: 通道起止（2026-10-18 新增，按通道分页看细节；nch=0 表示全部）"""
    if not _wave_report_access_ok(request, rid):
        from fastapi.responses import Response as _Resp
        return _Resp(content="<svg width=400 height=100><text y=50 fill=red>Report not found</text></svg>",
                     media_type="image/svg+xml", status_code=404)
    svg = gen_waveform_svg(rid, page=page, ch0=ch0, nch=nch)
    from fastapi.responses import Response
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})


def gen_waveform_svg(rid: str, page: int = -1, ch0: int = 0, nch: int = 0) -> str:
    """从数据库读取报告数据，生成纯SVG波形图（每通道一条原始波形曲线，统一颜色）"""
    def esc(s):
        return str(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;")

    if not rid:
        return f"<svg width=400 height=100><text y=50 fill=red>Missing report ID</text></svg>"
    try:
        from auth import get_db
        conn = get_db()
        row = conn.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone()
        conn.close()
        if not row:
            return f"<svg width=400 height=100><text y=50 fill=red>Report not found</text></svg>"
        d = _unpack_row(row)
        analysis = d.get("analysis", {}) or {}
        wp = analysis.get("waveform_preview", {}) or {}
        chs = wp.get("channels", {}) or {}
        if not chs:
            return f"<svg width=400 height=100><text y=50 fill=#888>No waveform data</text></svg>"

        ch_names_all = list(chs.keys())
        _total_ch = len(ch_names_all)
        # 2026-10-18 通道分页：63 通道塞进一屏只有 10px/通道，波形会糊成实心带子（用户判定「假」）。
        # 允许按 ch0/nch 只渲染一段通道，行高就能回到 20px 上下、看得出波形。
        _want_n = nch if (nch and nch > 0) else _total_ch
        _c0 = max(0, min(int(ch0 or 0), max(0, _total_ch - 1)))
        ch_names = ch_names_all[_c0:_c0 + _want_n] or ch_names_all
        nch = len(ch_names)
        npts = len(chs[ch_names[0]]) if nch else 0
        if npts < 2:
            return f"<svg width=400 height=100><text y=50 fill=#888>Insufficient data points ({npts})</text></svg>"

        times = wp.get("times", [])

        # ── 分页窗口：page>=0 时每屏 10 秒（长文件逐页浏览），缺省(-1)整段兼容 ──
        t0_all = float(times[0]) if len(times) > 1 else 0.0
        dur_all = (float(times[-1]) - t0_all) if len(times) > 1 else (npts / float(wp.get("sampling_rate") or 128))
        dur_all = max(dur_all, 1e-9)
        PAGE_SECONDS = 10
        if page >= 0 and dur_all > 30:
            total_pages = max(1, int(math.ceil(dur_all / PAGE_SECONDS)))
            page = max(0, min(int(page), total_pages - 1))
            t_w0 = t0_all + page * PAGE_SECONDS
            t_w1 = min(t0_all + dur_all, t_w0 + PAGE_SECONDS)
            if len(times) > 1:
                from bisect import bisect_left
                i0 = bisect_left(times, t_w0)
                i1 = min(npts, bisect_left(times, t_w1) + 1)
                times = times[i0:i1]
                chs = {_c: [vals[i] for i in range(i0, i1)] for _c, vals in chs.items()}
                npts = len(times)
            else:
                i0 = int(page * npts / total_pages)
                i1 = min(npts, i0 + max(1, int(math.ceil(npts / total_pages))))
                times = times[i0:i1]
                chs = {_c: [vals[i] for i in range(i0, i1)] for _c, vals in chs.items()}
                npts = len(times)
        # 限制单页 SVG 渲染点数（窗口已裁剪，防御极端情况）
        MAX_RENDER_PTS = 3000
        if npts > MAX_RENDER_PTS:
            _step = npts / MAX_RENDER_PTS
            _idxs = [min(npts - 1, int(round(i * _step))) for i in range(MAX_RENDER_PTS)]
            times = [times[i] for i in _idxs]
            chs = {_c: [vals[i] for i in _idxs] for _c, vals in chs.items()}
            npts = len(times)

        # 所有通道统一颜色（不再用颜色区分任何波形）
        LINE_COLOR = "#38bdf8"  # 统一的浅蓝

        # 时间轴：每屏固定宽度（10 秒 → 1000px），x 坐标按窗口时间映射
        LW = 65  # 左侧通道名宽度
        t0 = float(times[0]) if len(times) > 1 else 0.0
        dur = (float(times[-1]) - t0) if len(times) > 1 else (npts / float(wp.get("sampling_rate") or 128))
        dur = max(dur, 1e-9)
        # 统一绘图宽度：所有时长文件波形一致铺满显示区域（短文件不再只有 835px 偏窄留白）
        PLOT_W = 1300
        W = LW + PLOT_W + 15
        # 自适应行高：通道多时压扁，保证 64/128 通道也能一屏放下
        laneH = max(10, min(22, int(640 / nch)))  # 固定总高度(~640px)
        H = laneH * nch + 30

        svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" style="background:#1a1a2e;font-family:monospace">']
        # 全局统一比例：用所有通道合并后的 p95，保留各通道真实振幅差异（避免每条都填满、像人工生成）
        _allv = sorted([abs(v) for _vals in chs.values() for v in _vals])
        gp95 = _allv[min(int(len(_allv)*0.95), len(_allv)-1)] or 1
        for i, ch in enumerate(ch_names):
            y = i * laneH + laneH//2
            svg.append(f'<line x1="{LW}" y1="{y}" x2="{W}" y2="{y}" stroke="#333" stroke-width="0.5" stroke-dasharray="3 3"/>')
            svg.append(f'<text x="{LW-4}" y="{y+3}" fill="#aab" font-size="{min(11, max(8, 200//nch))}" text-anchor="end">{esc(ch)}</text>')
            vals = chs[ch]
            if len(vals) < 2: continue
            sc = (laneH * 0.45) / gp95  # 全局统一比例，保留各通道真实振幅差异
            # 2026-10-18：**不再钳位到 ±gp95**。原来 max(-cl, min(cl, v)) 会把所有尖峰削成平顶、
            # 每行都填满 ⇒ 看起来像人造波形（用户判定「很假」）；客户端渲染器不钳位、按真实幅度
            # 自由伸展，观感更接近 EDFbrowser。这里与客户端统一。
            if len(times) == len(vals):
                pts = "M" + "".join(f" {LW + (float(times[j])-t0)/dur*PLOT_W:.1f},{y - vals[j]*sc:.2f}" for j in range(len(vals)))
            else:
                pts = "M" + "".join(f" {LW + j/(npts-1)*PLOT_W:.1f},{y - vals[j]*sc:.2f}" for j in range(len(vals)))
            svg.append(f'<path d="{pts}" stroke="{LINE_COLOR}" stroke-width="0.8" fill="none" opacity="0.9"/>')

        # 时间刻度：按真实时间分布（0, dur/5, …, dur）
        # 2026-10-18：标注**文件绝对时间**（t0 + t）。原来只写窗口内相对时间，
        # 分页到第 2 页时坐标轴又从 0s 开始，与实际 10~20s 的内容对不上。
        for i in range(6):
            t = i * dur / 5
            x = LW + (i / 5) * PLOT_W
            svg.append(f'<text x="{x:.1f}" y="{H-4}" fill="#667" font-size="9" text-anchor="middle">{t0 + t:.1f}s</text>')
        svg.append("</svg>")
        return "".join(svg)
    except Exception as e:
        return f"<svg width=400 height=100><text y=50 fill=red>Error: {esc(str(e))}</text></svg>"

@app.post("/api/eeg-simulator/generate")
async def eeg_simulator_generate(request: Request, _uid: Optional[int] = Depends(optional_user_id)):
    # ── Auth：游客可用（无需登录）────────────────────────────────────
    # 产品定位：EEG 模拟器属于「零门槛体验」入口，不要求注册即可生成信号。
    # 生成成本可控（参数已做范围校验），且不写入任何用户数据。
    # 仅「保存预设到账户」(/api/sim-presets) 仍需登录。
    try:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not EEG_SIMULATOR_AVAILABLE:
            return {"success": False, "error": f"EEG simulator module not available: {EEG_SIMULATOR_ERROR}"}

        # ── 参数范围校验（避免把非法值传给底层 numpy，暴露技术性错误）──
        def _f(name: str, default: float, lo: float, hi: float) -> float:
            try:
                v = float(body.get(name, default))
            except (TypeError, ValueError):
                v = default
            if v < lo or v > hi:
                raise ValueError(f"参数 {name} 必须在 {lo:g}~{hi:g} 之间")
            return v

        def _i(name: str, default: int, lo: int, hi: int) -> int:
            try:
                v = int(body.get(name, default))
            except (TypeError, ValueError):
                v = default
            if v < lo or v > hi:
                raise ValueError(f"参数 {name} 必须在 {lo}~{hi} 之间")
            return v

        # 修复：模拟器生成大参数时可达数十秒 numpy 计算 → 放线程池，不阻塞事件循环
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: generate_synthetic_eeg(
                duration_sec=_f("duration_sec", 10.0, 1.0, 300.0),
            sampling_rate=_i("sampling_rate", 250, 16, 4096),
            n_channels=_i("n_channels", 8, 1, 256),
            alpha_power=_f("alpha_power", 1.0, 0.0, 10.0),
            beta_power=_f("beta_power", 0.5, 0.0, 10.0),
            theta_power=_f("theta_power", 0.3, 0.0, 10.0),
            delta_power=_f("delta_power", 0.8, 0.0, 10.0),
            gamma_power=_f("gamma_power", 0.1, 0.0, 10.0),
            alpha_freq=_f("alpha_freq", 10.0, 1.0, 50.0),
            beta_freq=_f("beta_freq", 20.0, 5.0, 80.0),
            theta_freq=_f("theta_freq", 6.0, 1.0, 30.0),
            delta_freq=_f("delta_freq", 3.0, 0.1, 10.0),
            gamma_freq=_f("gamma_freq", 50.0, 30.0, 100.0),
            noise_level=_f("noise_level", 0.1, 0.0, 2.0),
            artifact_blink=bool(body.get("artifact_blink", False)),
            artifact_muscle=bool(body.get("artifact_muscle", False)),
            artifact_powerline=bool(body.get("artifact_powerline", False)),
            ),
        )
        return result
    except ValueError as ve:
        return {"success": False, "error": str(ve)}
    except Exception as e:
        import traceback
        return {"success": False, "error": "参数无效，请检查后重试",
                "detail": traceback.format_exc() if os.getenv("DEBUG") else "Enable DEBUG=1 for details"}

@app.get("/api/eeg-simulator/presets")
def eeg_simulator_presets():
    if not EEG_SIMULATOR_AVAILABLE:
        return {"success": False, "error": f"EEG simulator module not available: {EEG_SIMULATOR_ERROR}"}
    return {"success": True, "presets": get_preset_states()}

# 2026-11-27: warm reports list cache on startup (first call parses all report JSON, ~60s)
def _warm_reports_list_bg():
    try:
        import requests as _rq, time as _t
        _t.sleep(2)
        _conn = get_db()
        _uids = [r[0] for r in _conn.execute("SELECT DISTINCT user_id FROM reports WHERE user_id IS NOT NULL").fetchall()]
        _conn.close()
        for _u in _uids:
            try:
                _tk = create_access_token({"sub": str(_u), "username": "warmup"})
                _rq.get("http://127.0.0.1:8000/api/reports/list", headers={"Authorization": "Bearer " + _tk}, timeout=180)
                print("[WARM] reports cache warmed for uid", _u, flush=True)
            except Exception as _e:
                print("[WARM] uid", _u, "failed:", str(_e)[:80], flush=True)
    except Exception as _e:
        print("[WARM] skipped:", str(_e)[:80], flush=True)


try:
    import threading as _th
    _th.Thread(target=_warm_reports_list_bg, daemon=True).start()
except Exception:
    pass
