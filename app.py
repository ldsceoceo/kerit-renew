#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kerit Cloud 每日 heartbeat 自动续期（weirdhost-renew2 基座移植版）.

骨架照抄 weirdhost-renew2/app.py（eooce 系）：
  open_browser（patchright 真 Chrome 有头 + xvfb）/ Cookie 优先→账密回退 /
  API 预检门控 / eooce 风 TG / 三态 exit 码 / ubuntu+xvfb+sing-box workflow。

本站差异（billing.kerit.cloud，见 renew.js 逆向结论，逻辑同构移植）：
  1. 门控 decideGate 与前端 renderFree 同构：
     renewDisabled = capReached || atCeiling || abuse，
     数据源 GET /api/free/status（纯 cookie）。SKIP 免开浏览器，GO 走浏览器。
  2. 验证是 hCaptcha（非 Turnstile）：checkbox 在 hcaptcha iframe 内，
     token 字段 [name="h-captcha-response"]；拖拽题（将正确的形状放入空白格中）
     不硬解，fail-fast + TG 告警转人工。
  3. 无障碍 cookie hc_accessibility（域 .hcaptcha.com，secret HC_ACCESSIBILITY）：
     种上后视觉/拖拽题直接跳过，只留 checkbox 或直接放行。本脚本最高优先级注入。
  4. 续期按钮 #free-renew-btn（稳定 id，disabled 为初始态）：等出现→读 .fh-hint→
     等使能（30s）→真鼠标点击→toast 'Heartbeat sent — +1 day' +
     seconds_left +86400 复核。kguard 头由页内 fetch 自动带，脚本不仿造。
  5. 旧 renew.js（Node + 原生 playwright headless）保留对照，不再维护。

过盾点击法按 weirdhost-blind-click-case 移植，但针对 hCaptcha 调整：
  hCaptcha iframe 位置稳定（右侧卡片），不做全屏视觉搜索，直接 iframe 盒坐标
  单点（复选框约在框内左侧 x≈18~34，垂直居中），人形时序，与 Hiden-renew 实测一致。
  毒化铁律同样有效：点击前禁重型 DOM 枚举，单点只打一次，token 轮询轻量。
"""

import os
import re
import sys
import time
import json
import random
import subprocess

                                                       
                                             
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from patchright.sync_api import sync_playwright
    USING_PATCHRIGHT = True
except ImportError:
    try:
        from playwright.sync_api import sync_playwright
        USING_PATCHRIGHT = False
    except ImportError:
        sync_playwright = None
        USING_PATCHRIGHT = False

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False


                         
def _env(*names, default=""):
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v
    return default


EMAIL = _env("KERIT_EMAIL", "EMAIL")
PASSWORD = _env("KERIT_PASSWORD", "PASSWORD")
AUTH_STATE_RAW = _env("AUTH_STATE", "AUTH_STATE_FILE")                            
HC_ACCESSIBILITY = _env("HC_ACCESSIBILITY")                                    
GH_TOKEN = _env("GH_TOKEN")
AUTO_UPDATE_STATE = _env("AUTO_UPDATE_STATE", default="false").lower() in ("1", "true", "yes", "y", "on")
TG_CHAT_ID = _env("TG_CHAT_ID")
TG_BOT_TOKEN = _env("TG_BOT_TOKEN")
DRY_RUN = _env("DRY_RUN", default="false").lower() in ("1", "true", "yes", "y", "on")

BASE_URL = _env("DASHBOARD_URL", default="https://billing.kerit.cloud/dashboard").rstrip("/")
API_BASE = _env("API_BASE", default="https://billing.kerit.cloud").rstrip("/")
DOMAIN = "billing.kerit.cloud"
SHOT_DIR = _env("SHOT_DIR", default="screenshots")

                                                                           
IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
PROXY_SERVER = os.environ.get("PROXY_SERVER") or "http://127.0.0.1:1081"
REQUESTS_PROXIES = {"http": PROXY_SERVER, "https": PROXY_SERVER} if IS_PROXY else None

HCAPTCHA_IFRAME_SELECTOR = 'iframe[src*="hcaptcha.com"]'

                                           
                                                       
HC_BLIND_DX = 29
HC_BLIND_DY = 39

if sys.platform == "win32":
    DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
else:
    DEFAULT_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")


def log(message):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def human_delay(a=3.0, b=7.0):
    time.sleep(random.uniform(a, b))


def safe_shot(page, name):
    """截图统一落 SHOT_DIR（供 CI artifact 收集），失败静默。"""
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        p = os.path.join(SHOT_DIR, name if name.endswith(".png") else name + ".png")
        page.screenshot(path=p, timeout=8000)
        return p
    except Exception:
        return None


STEALTH_JS = """
try {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
} catch (e) {}
"""


# ============================================================
                                      
# ============================================================

def get_current_ip(proxy_server=None):
    if not HAS_REQUESTS:
        return "获取失败"
    proxies = {"http": proxy_server, "https": proxy_server} if (proxy_server and IS_PROXY) else None
    try:
        resp = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
        if resp.status_code == 200:
            return resp.text.strip()
        return "获取失败"
    except Exception as e:
        log(f"❌ 获取出口IP失败: {e}")
        return "获取失败"


def _mask_email():
    e = EMAIL or ""
    if "@" in e:
        name, domain = e.split("@", 1)
        return f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else f"{name}@{domain}"
    return e[:2] + "****" if e else "AUTH_STATE登录"


def send_telegram_notification(status, before, after, current_ip="未知", note=""):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        log("⚠️ Telegram 未配置，跳过通知")
        return False
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    text = (
        "🎰 Kerit 续期报告\n\n"
        f"{status}\n"
        f"📧 账号: {_mask_email()}\n"
        f"⏱ 续期前剩余时间:{before}\n"
        f"⏱ 续期后剩余时间:{after}\n"
        f"🌐 续期使用IP: {current_ip}\n"
        f"🕒 续期时间：{now}"
    )
    if note:
        text += f"\n📝 {note[:200]}"
    try:
        import urllib.request
        data = json.dumps({"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
                                     data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status == 200:
                log("✅ Telegram 通知发送成功")
                return True
            log(f"❌ Telegram 通知失败: HTTP {r.status}")
            return False
    except Exception as e:
        log(f"❌ Telegram 通知异常: {e}")
        return False


# ============================================================
                                          
# ============================================================

def decide_gate(d):
    """输入 /api/free/status 回包，输出决策 dict(decision/note/...)。

    renewDisabled = capReached || atCeiling || abuse
      capReached = renews_this_week >= renews_per_week(默认7)
      atCeiling  = seconds_left > (max_days - 1) * 86400
    """
    if not d or not isinstance(d, dict):
        return {"decision": "FALLBACK", "note": "状态回包为空"}
    if d.get("has_server") is False:
        return {"decision": "SKIP", "note": "名下无免费机(has_server=false)，无需续期"}
    if d.get("has_server") is not True:
        return {"decision": "FALLBACK", "note": "状态回包缺 has_server 字段"}
    s = d.get("server") or {}
                                                                         
    if s.get("abuse") or d.get("abuse") or s.get("abuse_suspended"):
        reason = s.get("suspend_reason") or "TOS 违规停机（按钮不渲染，永久不可续）"
        return {"decision": "FAIL", "note": reason}
    if s.get("suspended") and not s.get("seconds_left"):
        return {"decision": "GO", "note": "已停机，需 heartbeat 拉起"}
    try:
        renews = float(s.get("renews_this_week") or 0)
    except (TypeError, ValueError):
        renews = 0
    try:
        cap = float(d.get("renews_per_week") or 7)
    except (TypeError, ValueError):
        cap = 7
    try:
        max_days = float(d.get("max_days") or 7)
    except (TypeError, ValueError):
        max_days = 7
    try:
        left = float(s.get("seconds_left") or 0)
    except (TypeError, ValueError):
        left = 0
    if renews >= cap:
        return {"decision": "SKIP", "note": f"本周次数用完({int(renews)}/{int(cap)})",
                "left": left, "renews": renews, "cap": cap}
    if left > (max_days - 1) * 86400:
        return {"decision": "SKIP", "note": f"已顶满{int(max_days)}天 (剩余{round(left / 86400, 1)}天)",
                "left": left, "renews": renews, "cap": cap}
    return {"decision": "GO", "note": f"可续期 (剩余{round(left / 3600, 1)}h, 本周{int(renews)}/{int(cap)})",
            "left": left, "renews": renews, "cap": cap}


def _fmt_left(left):
    try:
        return f"{round(float(left) / 3600, 1)}h"
    except (TypeError, ValueError):
        return "?"


# ============================================================
                                
# ============================================================

def load_auth_state():
    """读取 AUTH_STATE（内联 JSON / base64(JSON) / 文件路径），返回 storageState dict 或 None。"""
    candidates = []
    if AUTH_STATE_RAW and os.path.exists(AUTH_STATE_RAW):
        try:
            with open(AUTH_STATE_RAW, encoding="utf-8") as f:
                candidates.append(f.read())
        except Exception:
            pass
    if AUTH_STATE_RAW and AUTH_STATE_RAW not in candidates:
        candidates.append(AUTH_STATE_RAW)

    def strip_prefix(s):
        t = (s or "").strip()
        m = re.match(r"^(?:(?:const|let|var)\s+)?storageState\s*[:=]\s*(\{[\s\S]*\})\s*;?\s*$", t)
        if m:
            return m.group(1)
        i, j = t.find("{"), t.rfind("}")
        if i > 0 and j > i:
            sub = t[i:j + 1]
            try:
                json.loads(sub)
                return sub
            except Exception:
                pass
        return t

    for c in candidates:
        cleaned = strip_prefix(c)
        tries = [cleaned]
        try:
            import base64
            tries.append(base64.b64decode(cleaned).decode("utf-8"))
        except Exception:
            pass
        for t in tries:
            try:
                j = json.loads(t)
                if j and (isinstance(j.get("cookies"), list) or isinstance(j.get("origins"), list)):
                    return j
            except Exception:
                continue
    if AUTH_STATE_RAW:
        log(f"⚠️ AUTH_STATE 已配置({len(AUTH_STATE_RAW)}字)但解析失败：需纯JSON{{\"cookies\":[],\"origins\":[]}}")
    return None


def cookie_header_from_state(state):
    try:
        return "; ".join(f"{c['name']}={c['value']}" for c in state.get("cookies", []))
    except Exception:
        return ""


def apply_storage_state(context, page, state):
    """storageState 注入：优先整包 new_context 时带入；此处处理 context 已建好的情况。"""
    try:
        for c in state.get("cookies", []):
            ck = {"name": c["name"], "value": c["value"],
                  "domain": c.get("domain") or DOMAIN, "path": c.get("path") or "/"}
            for k in ("expires", "httpOnly", "secure", "sameSite"):
                if c.get(k) is not None and not (k == "expires" and c.get(k) == -1):
                    ck[k] = c[k]
            try:
                context.add_cookies([ck])
            except Exception:
                continue
    except Exception as e:
        log(f"⚠️ cookie 注入异常: {e}")
                                                     
    try:
        for o in state.get("origins", []):
            origin = o.get("origin", "")
            items = o.get("localStorage", []) or []
            if DOMAIN not in origin or not items:
                continue
            page.evaluate(
                """(items) => { for (const kv of items) {
                    try { localStorage.setItem(kv.name, kv.value); } catch (e) {} } }""",
                [{"name": kv.get("name"), "value": kv.get("value")} for kv in items],
            )
    except Exception:
        pass


def inject_hc_accessibility(context):
    """注入 hCaptcha 无障碍 cookie（hc_accessibility @ .hcaptcha.com）。

    种上后视觉/拖拽题直接跳过。值来自 secret HC_ACCESSIBILITY（定期刷新，见
    dashboard.hcaptcha.com/welcome_accessibility），脚本只读 env，不自存。"""
    if not HC_ACCESSIBILITY:
        log("ℹ️ 未配置 HC_ACCESSIBILITY（如弹拖拽题将无法跳过）")
        return False
    try:
        context.add_cookies([{
            "name": "hc_accessibility", "value": HC_ACCESSIBILITY,
            "domain": ".hcaptcha.com", "path": "/",
            "expires": int(time.time()) + 3600 * 24 * 30,
            "httpOnly": False, "secure": True, "sameSite": "None",
        }])
        log("✅ 已注入 hc_accessibility（无障碍豁免）")
        return True
    except Exception as e:
        log(f"⚠️ 无障碍 cookie 注入失败: {e}")
        return False


# ============================================================
                                              
# ============================================================

def api_free_status(state):
    if not HAS_REQUESTS:
        return {"decision": "FALLBACK", "note": "无 requests，回退浏览器"}
    if not state:
        return {"decision": "FALLBACK", "note": "无登录态"}
    try:
        r = requests.get(f"{API_BASE}/api/free/status", headers={
            "Accept": "application/json",
            "Cookie": cookie_header_from_state(state),
            "Referer": f"{API_BASE}/dashboard",
            "User-Agent": DEFAULT_UA,
        }, proxies=REQUESTS_PROXIES, timeout=20)
    except Exception as e:
        return {"decision": "FALLBACK", "note": f"预检请求异常({str(e)[:60]})，回退浏览器"}
    if r.status_code == 401:
        return {"decision": "FALLBACK", "note": "登录态失效(HTTP 401)，回退浏览器"}
    if r.status_code != 200:
        return {"decision": "FALLBACK", "note": f"HTTP {r.status_code}（可能被 CF 拦），回退浏览器"}
    try:
        g = decide_gate(r.json())
        g["data"] = r.json()
        return g
    except Exception:
        return {"decision": "FALLBACK", "note": "回包无法解析，回退浏览器"}


# ============================================================
                                      
# ============================================================

def open_browser(p, state=None):
    proxy_arg = {"server": PROXY_SERVER} if IS_PROXY else None
    ctx_kwargs = {}
    if proxy_arg:
        ctx_kwargs["proxy"] = proxy_arg
                                                 
    state_applied = False
    if state and isinstance(state.get("cookies"), list):
        try:
            ctx_kwargs["storage_state"] = state
            state_applied = True
        except Exception:
            pass
    if USING_PATCHRIGHT:
                                                                
                                                  
        browser = p.chromium.launch(channel="chrome", headless=False,
                                    args=["--disable-infobars",
                                          "--window-size=1920,1080"], proxy=proxy_arg)
        ctx = browser.new_context(viewport=None, **ctx_kwargs)
        page = ctx.new_page()
        return browser, page, state_applied
    log("⚠️ 未安装 patchright（建议 pip install patchright），退回原生 playwright，过盾能力较弱")
    browser = p.chromium.launch(channel="chrome", headless=False,
                                args=["--no-sandbox", "--disable-blink-features=AutomationControlled",
                                      "--disable-infobars"])
    ctx = browser.new_context(viewport={"width": 1920, "height": 1080},
                              user_agent=DEFAULT_UA, **ctx_kwargs)
    page = ctx.new_page()
    page.add_init_script(STEALTH_JS)
    return browser, page, state_applied


# ============================================================
                                                    
# ============================================================

def _get_hcaptcha_token(page):
    """h-captcha-response token（>20 视为就绪）。"""
    try:
        return page.evaluate(
            """() => {
                const el = document.querySelector('[name="h-captcha-response"]');
                const v = el ? (el.value || '') : '';
                return v && v.length > 20 ? v : '';
            }"""
        )
    except Exception:
        return ""


def _hcaptcha_checkbox_checked(page):
    """框内 #checkbox（稳定 div，28x28，role=checkbox）的 aria-checked 状态。"""
    try:
        for frame in page.frames:
            if "hcaptcha.com" not in (frame.url or ""):
                continue
            try:
                v = frame.evaluate(
                    """() => { const c = document.getElementById('checkbox');
                        return c ? c.getAttribute('aria-checked') : ''; }""")
                if v == "true":
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _find_checkbox_frame(page):
    """在所有 hcaptcha frame 里找已渲染出 #checkbox 的 frame（widget 脚本慢，需轮询等）。"""
    try:
        for frame in page.frames:
            if "hcaptcha.com" not in (frame.url or ""):
                continue
            try:
                if frame.evaluate("() => !!document.getElementById('checkbox')"):
                    return frame
            except Exception:
                continue
    except Exception:
        pass
    return None


def _wait_checkbox_frame(page, timeout=30):
    """等 checkbox 渲染出来（轻量 getElementById 轮询，1s 一次）。"""
    start = time.time()
    while time.time() - start < timeout:
        f = _find_checkbox_frame(page)
        if f is not None:
            return f
        time.sleep(1)
    return None


def _hcaptcha_max_frame_h(page):
    """当前可见 hCaptcha iframe 的最大高度（挑战弹起时框体会显著长高）。"""
    mh = 0
    try:
        for handle in page.query_selector_all(HCAPTCHA_IFRAME_SELECTOR):
            try:
                box = handle.bounding_box()
                if box and box["width"] > 10 and box["height"] > 10:
                    mh = max(mh, box["height"])
            except Exception:
                continue
    except Exception:
        pass
    return mh


def _is_drag_challenge_open(page, base_h=0):
    """拖拽/拼图题是否弹起（需人工/无障碍 cookie，CI 内不硬解）。

    注意挑战内容在跨域 iframe 内，body 文本读不到，必须看框体是否展开。"""
    try:
        if base_h and _hcaptcha_max_frame_h(page) >= max(base_h + 80, 250):
            return True
    except Exception:
        pass
    try:
        return page.evaluate(
            """() => {
                const t = document.body ? document.body.innerText.slice(0, 4000) : '';
                return t.includes('将正确的形状放入空白格中')
                    || t.includes('选择正确的形状')
                    || (/drag/i.test(t) && /shape/i.test(t));
            }"""
        )
    except Exception:
        return False


def _find_visible_hcaptcha_frames(page):
    """可见且在视口内的 hCaptcha iframe（场外待命的框一律排除）。"""
    result = []
    try:
        vw = page.evaluate("() => window.innerWidth") or 1920
        vh = page.evaluate("() => window.innerHeight") or 1080
    except Exception:
        vw, vh = 1920, 1080
    try:
        for handle in page.query_selector_all(HCAPTCHA_IFRAME_SELECTOR):
            try:
                box = handle.bounding_box()
                if not box or box["width"] <= 10 or box["height"] <= 10:
                    continue
                                                      
                cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                if -50 <= cx <= vw + 50 and -50 <= cy <= vh + 50:
                    result.append(handle)
            except Exception:
                continue
    except Exception:
        pass
    return result


def _frame_box(page, frame):
    """含 #checkbox 的那个 frame 的 iframe 盒（frame.frame_element 精确定位，
    不再猜 handles[-1] 是哪个框）。"""
    try:
        handle = frame.frame_element()
        return handle.bounding_box() if handle else None
    except Exception:
        return None


def _human_click(page, x, y):
    """人形真鼠标点击（Hiden-renew 实测时序）：预移→停→移到目标→停→down→up。"""
    try:
        page.mouse.move(x - random.uniform(30, 60), y + random.uniform(-8, 8))
        time.sleep(random.uniform(0.15, 0.4))
        page.mouse.move(x, y)
        time.sleep(random.uniform(0.05, 0.2))
        page.mouse.down()
        time.sleep(random.uniform(0.04, 0.1))
        page.mouse.up()
        return True
    except Exception as e:
        log(f"⚠️ 鼠标点击异常: {e}")
        return False


def _poll_captcha_result(page, base_h, timeout):
    """轮询验收：True（通过）/ 'DRAG'（挑战弹起）/ False（超时）。只读，不再点。"""
    start = time.time()
    while time.time() - start < timeout:
        if _get_hcaptcha_token(page) or _hcaptcha_checkbox_checked(page):
            return True
        if _is_drag_challenge_open(page, base_h):
            return "DRAG"
        time.sleep(2)
    return False


def hcaptcha_blind_pass(page, wait_first=60, wait_retry=30, max_rounds=2):
    """hCaptcha 盲点为主：等渲染 → 盲点坐标先打 → 元素盒坐标 → 元素直点收尾。

    落点顺序（每轮内）：iframe 盒 + 校准偏移 (HC_BLIND_DX, HC_BLIND_DY) →
    #checkbox 元素盒中心 → #checkbox 元素直点。验收只读（token / aria-checked /
    框体展开），限 max_rounds 轮。
    返回 True（验证通过）/ 'DRAG'（挑战弹起，转人工）/ False（超时）。"""
    if _get_hcaptcha_token(page) or _hcaptcha_checkbox_checked(page):
        log("✅ hCaptcha 已通过，无需点击")
        return True
    if not _find_visible_hcaptcha_frames(page):
        log("ℹ️ 未检测到 hCaptcha 验证框，无需验证。")
        return True
    base_h = _hcaptcha_max_frame_h(page)
    for rnd in range(1, max_rounds + 1):
                                                
        frame = _wait_checkbox_frame(page, timeout=wait_first if rnd == 1 else wait_retry)
        if frame is None:
            log(f"⚠️ 第 {rnd} 轮：checkbox 迟迟未渲染，跳过本轮")
            continue
                                      
                                                           
        box = _frame_box(page, frame)
        if box:
            x = box["x"] + HC_BLIND_DX + random.uniform(-3, 3)
            y = box["y"] + HC_BLIND_DY + random.uniform(-3, 3)
            try:
                vw = page.evaluate("() => window.innerWidth") or 1920
                vh = page.evaluate("() => window.innerHeight") or 1080
            except Exception:
                vw, vh = 1920, 1080
            if not (0 <= x <= vw and 0 <= y <= vh):
                log(f"⚠️ 盲点 ({int(x)},{int(y)}) 在视口外，跳过（框定位异常）")
            else:
                log(f"🖱️ 第 {rnd} 轮盲点 ({int(x)},{int(y)}) [偏移+{HC_BLIND_DX}+{HC_BLIND_DY}]...")
                _human_click(page, x, y)
            r = _poll_captcha_result(page, base_h, 20)
            if r is True:
                log("✅ hCaptcha 验证通过！（盲点命中）")
                return True
            if r == "DRAG":
                log("🧩 挑战弹起（需人工或刷新无障碍 cookie），本次不再硬解。")
                safe_shot(page, "kerit-drag.png")
                return "DRAG"
                                            
        try:
            ebox = frame.locator("#checkbox").first.bounding_box(timeout=5000)
        except Exception:
            ebox = None
        if ebox:
            ex, ey = ebox["x"] + ebox["width"] / 2, ebox["y"] + ebox["height"] / 2
            log(f"🖱️ 第 {rnd} 轮元素盒坐标 ({int(ex)},{int(ey)})...")
            _human_click(page, ex, ey)
            r = _poll_captcha_result(page, base_h, 15)
            if r is True:
                log("✅ hCaptcha 验证通过！（元素盒命中）")
                return True
            if r == "DRAG":
                log("🧩 挑战弹起（需人工或刷新无障碍 cookie），本次不再硬解。")
                safe_shot(page, "kerit-drag.png")
                return "DRAG"
                               
        try:
            frame.locator("#checkbox").first.click(timeout=5000)
            log(f"🖱️ 第 {rnd} 轮元素直点收尾")
        except Exception as e:
            log(f"⚠️ 第 {rnd} 轮元素直点失败：{str(e).split(chr(10))[0][:100]}")
            continue
        r = _poll_captcha_result(page, base_h, 45)
        if r is True:
            log("✅ hCaptcha 验证通过！（元素直点命中）")
            return True
        if r == "DRAG":
            log("🧩 挑战弹起（需人工或刷新无障碍 cookie），本次不再硬解。")
            safe_shot(page, "kerit-drag.png")
            return "DRAG"
        log(f"⏳ 第 {rnd} 轮未过，复查框体状态…")
    log("❌ hCaptcha 验证超时。")
    safe_shot(page, "kerit-captcha-timeout.png")
    return False


# ============================================================
                                     
# ============================================================

def _is_logged_in(page):
    try:
        url = page.url or ""
        if DOMAIN not in url:
            return False
        if "/auth/login" in url or "/login" in url:
            return False
        txt = page.evaluate("() => (document.body.innerText || '').slice(0, 3000)") or ""
        return bool(re.search(r"Systems Online|Free Hosting|My Servers", txt, re.I))
    except Exception:
        return False


def login(page, state, state_applied=False):
                                                           
    if state:
        log("📇 尝试登录态注入...")
        try:
            if not state_applied:
                apply_storage_state(page.context, page, state)
            page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
            time.sleep(3)
            if _is_logged_in(page):
                log("✅ 登录态登录成功！")
                return True
            log("❌ 登录态失效，请更换")
        except Exception as e:
            log(f"⚠️ 登录态尝试异常: {e}")
                                     
    if not EMAIL or not PASSWORD:
        return False
    log("💣 尝试账号密码登录...")
    try:
        page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(2)
        user_input = page.locator('input[type="email"], input[name*="email" i]').first
        pwd_input = page.locator('input[type="password"]').first
        try:
            user_input.wait_for(state="visible", timeout=20000)
        except Exception:
            log("❌ 登录表单未出现。")
            safe_shot(page, "login_fail.png")
            return False
        user_input.fill(EMAIL, timeout=10000)
        human_delay(0.6, 1.2)
        pwd_input.fill(PASSWORD, timeout=10000)
        human_delay(1.0, 2.0)
        try:
            page.click('button[type="submit"]', timeout=8000)
        except Exception:
            user_input.press("Enter")
        time.sleep(3)
        if _is_logged_in(page):
            log("✅ 账号密码登录成功！")
            return True
        log("❌ 登录失败。")
        safe_shot(page, "login_fail.png")
        return False
    except Exception as e:
        log(f"❌ 登录异常: {e}")
        try:
            safe_shot(page, "login_fail.png")
        except Exception:
            pass
        return False


def goto_free_hosting(page):
    """dashboard 首页是总览，免费机卡片在 Free Hosting 子页。"""
    try:
        if page.locator("#free-renew-btn, #free-body").first.is_visible(timeout=2000):
            return True
    except Exception:
        pass
    try:
        nav = page.locator('aside a:has-text("Free Hosting"), nav a:has-text("Free Hosting")').first
        nav.wait_for(state="visible", timeout=10000)
        nav.click(timeout=5000)
        log("👆 已进入 Free Hosting 子页")
    except Exception as e:
        log(f"⚠️ 未找到 Free Hosting 导航: {str(e)[:100]}")
        return False
    try:
        page.locator("#free-body, #page-free").first.wait_for(state="attached", timeout=15000)
    except Exception:
        pass
    time.sleep(2)
    return True


def page_free_status(page):
    """页内读状态（页内 fetch 自动带 kguard 头+cookie，结果最准）。"""
    try:
        return page.evaluate(
            """async () => {
                try {
                    const r = await fetch('/api/free/status', {credentials: 'same-origin'});
                    const j = await r.json().catch(() => ({}));
                    return {ok: r.ok, status: r.status, data: j};
                } catch (e) { return {ok: false, status: 0, data: {}, error: String(e).slice(0, 100)}; }
            }"""
        )
    except Exception as e:
        return {"ok": False, "status": 0, "data": {}, "error": str(e)[:100]}


def renew_heartbeat(page, require_captcha=False):
    """heartbeat 续满循环：等按钮→读hint→等使能→hCaptcha→真鼠标点击→复核，GO 则下一轮。

    单次 +1 天，上限本周 cap（默认 7），8 次封顶；额度用完/顶满即停。
    返回 (result, before, after, note)，result ∈ SUCCESS / PENDING / NO_BUTTON / FAIL / DRAG。
    SUCCESS 的 note 含连续次数（如已续多次）。"""
    log("➡ 进入 heartbeat 续期流程...")
    st0 = page_free_status(page)
    g0 = decide_gate(st0["data"]) if st0.get("ok") else {"decision": "FALLBACK", "note": "页内状态读取失败"}
    before = _fmt_left((st0.get("data", {}).get("server") or {}).get("seconds_left")) if st0.get("ok") else "?"
    log(f"⏱️ 续期前剩余: {before} | 门控: {g0['decision']}({g0['note']})")
    if g0["decision"] == "SKIP":
        return ("PENDING", before, before, g0["note"])
    if g0["decision"] == "FAIL":
        try:
            safe_shot(page, "kerit-abuse.png")
        except Exception:
            pass
        return ("FAIL", before, before, g0["note"])

    if DRY_RUN:
        return ("PENDING", before, before, "DRY_RUN 演练，未点击")

                                                           
    btn = page.locator("#free-renew-btn")
    try:
        card = page.locator("#free-body").first
        card.scroll_into_view_if_needed(timeout=5000)
                             
        if not btn.is_visible(timeout=2000):
            card.click(timeout=5000)
            log("👆 已点击服务器卡片展开 heartbeat 区")
            time.sleep(2)
    except Exception as e:
        log(f"⚠️ 展开卡片跳过: {str(e)[:80]}")

    try:
        btn.wait_for(state="attached", timeout=15000)
    except Exception:
        log("❌ 按钮不存在（疑似 TOS 违规/未渲染）。")
        try:
            safe_shot(page, "kerit-nobutton.png")
        except Exception:
            pass
        return ("NO_BUTTON", before, before, "按钮不存在（疑似 TOS 违规/未渲染，需人工确认）")
    try:
        hint = page.locator(".fh-hint").first.inner_text(timeout=5000)
    except Exception:
        hint = ""
    if hint:
        log(f"📝 页面提示: {hint[:120]}")

    try:
        early_dis = btn.is_disabled()
    except Exception:
        early_dis = None
    if early_dis and re.search(r"topped up|weekly heartbeats used", hint, re.I):
        log(f"⏳ {hint[:100]}")
        return ("PENDING", before, before, hint[:100])

    try:
        page.wait_for_function(
            "() => { const b = document.getElementById('free-renew-btn'); return b && !b.disabled; }",
            timeout=30000)
        log("🔘 按钮已使能")
    except Exception:
        log("⏳ 按钮持续 disabled（周次数用完或已顶满）。")
        try:
            safe_shot(page, "kerit-disabled.png")
        except Exception:
            pass
        return ("PENDING", before, before,
                f"按钮持续 disabled: {hint[:100]}" if hint else "按钮持续 disabled（周次数用完或已顶满）")

                               
                                              
    import math
    try:
        cap_n = int((st0.get("data") or {}).get("renews_per_week") or 7)
    except (TypeError, ValueError):
        cap_n = 7
    max_rounds = min(max(cap_n, 1), 8)
    try:
        last_left = float((st0.get("data", {}).get("server") or {}).get("seconds_left") or 0)
    except (TypeError, ValueError):
        last_left = 0
    successes = 0
    after = before

    def _partial(fb_result, fb_note):
        if successes:
            return ("SUCCESS", before, after, f"连续续期 {successes} 次；后续：{fb_note}")
        return (fb_result, before, after, fb_note)

    for rnd in range(1, max_rounds + 1):
        if successes:
            log(f"── 第 {rnd} 次 heartbeat（已续 {successes} 次）──")
            try:
                page.wait_for_function(
                    "() => { const b = document.getElementById('free-renew-btn'); return b && !b.disabled; }",
                    timeout=30000)
            except Exception:
                return _partial("PENDING", "按钮未恢复使能（疑似已顶满/次数用完）")

                                         
                                               
                                                        
                                                     
        try:
            page.locator("#free-captcha").first.scroll_into_view_if_needed(timeout=5000)
            time.sleep(3)
        except Exception:
            pass
        api_captcha = require_captcha or (st0.get("ok") and bool(st0["data"].get("require_captcha")))
        widget_visible = len(_find_visible_hcaptcha_frames(page)) > 0
        already_passed = _get_hcaptcha_token(page) or _hcaptcha_checkbox_checked(page)
        if (api_captcha or widget_visible) and not already_passed:
            log("🛡️ 处理 hCaptcha checkbox（API 标记:"
                f"{api_captcha}，框体可见:{widget_visible}）…")
            safe_shot(page, "kerit-captcha.png")
            cap = hcaptcha_blind_pass(page)
            if cap == "DRAG":
                return _partial("DRAG", "拖拽/拼图题弹起，需人工或刷新无障碍 cookie")
            if cap is not True:
                log("⚠️ 未确认验证通过，仍将尝试点击，由页内逻辑判定...")
        elif already_passed:
            log("✅ hCaptcha 已通过（token/对钩就绪），直接点续期")
        try:
            safe_shot(page, "kerit-before-click.png")
        except Exception:
            pass

                                            
        try:
            btn.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass
        try:
            box = btn.bounding_box(timeout=5000)
        except Exception:
            box = None
        clicked = False
        if box:
            clicked = _human_click(page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        if not clicked:
            log("⚠️ 真鼠标点击失败，改用 JS 直触...")
            try:
                clicked = page.evaluate(
                    "() => { const b = document.getElementById('free-renew-btn');"
                    " if (!b) return false; b.click(); return true; }")
            except Exception:
                clicked = False
        if not clicked:
            try:
                safe_shot(page, "kerit-error.png")
            except Exception:
                pass
            return _partial("NO_BUTTON", "点击时按钮已消失")
        log(f"👆 已点击 Send a heartbeat（第 {rnd} 次）")
        time.sleep(4)
        try:
            safe_shot(page, "kerit-after-click.png")
        except Exception:
            pass

        try:
            body = (page.evaluate("() => (document.body.innerText || '').slice(0, 4000)") or "")
        except Exception:
            body = ""
        low = body.lower()
        if re.search(r"please complete the human check", body, re.I):
            return _partial("FAIL", "需要人工验证，本次无法自动续期")
        if re.search(r"please wait a moment|too many|rate limit", low):
            return _partial("PENDING", "触发限流/冷却")

        time.sleep(3)
        st1 = page_free_status(page)
        left1 = float((st1.get("data", {}).get("server") or {}).get("seconds_left") or float("nan")) \
            if st1.get("ok") else float("nan")
        if (re.search(r"heartbeat sent|\+1 day", body, re.I)
                or (math.isfinite(last_left) and math.isfinite(left1) and left1 - last_left > 80000)):
            successes += 1
            last_left = left1 if math.isfinite(left1) else last_left
            after = _fmt_left(left1) if st1.get("ok") else after
            log(f"🎉 第 {successes} 次续期成功（{before} ➔ {after}）")
            try:
                safe_shot(page, "kerit-verify.png")
            except Exception:
                pass
            g = decide_gate(st1["data"]) if st1.get("ok") else {"decision": "FALLBACK", "note": "复核读数失败"}
            if g["decision"] == "GO":
                log(f"🔁 {g['note']}，继续下一次…")
                human_delay(3.0, 5.0)
                continue
            return ("SUCCESS", before, after, f"连续续期 {successes} 次；{g['note']}")
        if re.search(r"could not renew|not yet|all .* weekly heartbeats used|topped up", low):
            return _partial("PENDING", "未到续期窗口/次数用完")
        try:
            safe_shot(page, "kerit-fail.png")
        except Exception:
            pass
        return _partial("FAIL", "点击完成但未能确认入账")

    return ("SUCCESS", before, after, f"连续续期 {successes} 次（达轮次上限）") \
        if successes else ("FAIL", before, before, "轮次用完仍未入账")


def dump_state_file(context, name="storage-state-final.json"):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        fp = os.path.join(SHOT_DIR, name)
        st = context.storage_state(path=fp)
        log(f"💾 登录态已导出 {name} ({len(json.dumps(st))} bytes)")
        return json.dumps(st)
    except Exception as e:
        log(f"⚠️ 导出登录态失败: {e}")
        return None


def update_github_secret(name, value):
    if not GH_TOKEN or not os.environ.get("GITHUB_REPOSITORY"):
        log("ℹ️ 未提供 GH_TOKEN/GITHUB_REPOSITORY，跳过回写 Secret")
        return False
    try:
        subprocess.run(["gh", "secret", "set", name, "--body", value,
                        "--repo", os.environ["GITHUB_REPOSITORY"]],
                       env={**os.environ, "GH_TOKEN": GH_TOKEN}, timeout=60, check=True)
        log(f"✅ 已更新 Secret: {name}")
        return True
    except Exception as e:
        log(f"⚠️ gh CLI 写入失败: {str(e)[:200]}")
        return False


# ============================================================
                          
# ============================================================

def run_selftest():
    cases = [
        ({}, "FALLBACK"),
        ({"has_server": False}, "SKIP"),
        ({"has_server": True, "server": {"abuse": True}}, "FAIL"),
        ({"has_server": True, "renews_per_week": 7, "max_days": 7,
          "server": {"renews_this_week": 7, "seconds_left": 3600}}, "SKIP"),
        ({"has_server": True, "renews_per_week": 7, "max_days": 7,
          "server": {"renews_this_week": 2, "seconds_left": 7 * 86400}}, "SKIP"),
        ({"has_server": True, "renews_per_week": 7, "max_days": 7,
          "server": {"renews_this_week": 2, "seconds_left": 3600}}, "GO"),
        ({"has_server": True, "server": {"suspended": True, "seconds_left": 0}}, "GO"),
        ({"has_server": True, "server": {"abuse_suspended": True,
          "suspend_reason": "TOS"}}, "FAIL"),
    ]
    passed = 0
    for i, (inp, want) in enumerate(cases, 1):
        got = decide_gate(inp)["decision"]
        ok = got == want
        passed += ok
        print(f"[{'PASS' if ok else 'FAIL'}] case{i}: want={want} got={got}")
    print(f"\nselftest: {passed}/{len(cases)} passed")
    sys.exit(0 if passed == len(cases) else 1)


def main():
    log(f"🔍 凭证检测: AUTH_STATE={'已配置' if AUTH_STATE_RAW else '未配置'}, "
        f"EMAIL={'已配置' if EMAIL else '未配置'}, PASSWORD={'已配置' if PASSWORD else '未配置'}, "
        f"HC_ACCESSIBILITY={'已配置' if HC_ACCESSIBILITY else '未配置'}")
    if sync_playwright is None:
        log("❌ 未安装 patchright/playwright（pip install patchright）")
        sys.exit(1)
    state = load_auth_state()
    if not state and not (EMAIL and PASSWORD):
        log("❌ 缺少登录凭证（AUTH_STATE 或 KERIT_EMAIL+KERIT_PASSWORD）")
        sys.exit(1)

    log(f"⚙️ 代理: {'已启用 ' + PROXY_SERVER if IS_PROXY else '直连模式'}")
    current_ip = get_current_ip(PROXY_SERVER)
    log(f"🎯 当前出口IP: {current_ip}")

                                         
    log("📡 API 预检中（capReached/atCeiling/abuse 门控，未到期免开浏览器）…")
    pre = api_free_status(state)
    log(f"📡 预检: {pre['decision']}({pre['note']})")
    if pre["decision"] == "SKIP":
        send_telegram_notification("⏳ 未到续期时间", _fmt_left(pre.get("left")), "—", current_ip, pre["note"])
        sys.exit(0)
    if pre["decision"] == "FAIL":
        send_telegram_notification("❌ 续期失败", "?", "?", current_ip, pre["note"])
        sys.exit(1)

    with sync_playwright() as p:
        browser = None
        try:
            log("🚀 启动反检测内核浏览器...")
            browser, page, state_applied = open_browser(p, state)
            inject_hc_accessibility(page.context)

            if not login(page, state, state_applied):
                send_telegram_notification("❌ 续期失败", "未知", "未知", current_ip, "登录失败")
                sys.exit(1)
            dumped = dump_state_file(page.context)
            if dumped and AUTO_UPDATE_STATE and GH_TOKEN:
                update_github_secret("AUTH_STATE", dumped)

            if not goto_free_hosting(page):
                send_telegram_notification("❌ 续期失败", "未知", "未知", current_ip, "未找到 Free Hosting 入口")
                sys.exit(1)

            result, before, after, note = renew_heartbeat(page)

            status_map = {"SUCCESS": "✅ 续期成功", "PENDING": "⏳ 未到续期时间",
                          "NO_BUTTON": "❌ 续期失败", "FAIL": "❌ 续期失败",
                          "DRAG": "🧩 需人工验证"}
            send_telegram_notification(status_map.get(result, result), before, after, current_ip, note)
            dump_state_file(page.context)
            sys.exit(0 if result in ("SUCCESS", "PENDING") else 1)
        except Exception as e:
            log(f"❌ 运行出错: {e}")
            sys.exit(1)
        finally:
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        run_selftest()
    main()
