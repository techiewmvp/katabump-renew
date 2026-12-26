#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KataBump 自动登录续期脚本
- 使用 SeleniumBase UC 模式处理 Cloudflare Turnstile
- 仅保留 ntfy 通知（已移除 Telegram）
"""

import os
import re
import sys
import time
import random
import subprocess
import requests
from seleniumbase import SB

# ==================== 配置（从环境变量读取）====================
EMAIL        = os.environ.get("KATABUMP_EMAIL") or ""
PASSWORD     = os.environ.get("KATABUMP_PASSWORD") or ""
NTFY_TOPIC   = os.environ.get("NTFY_TOPIC", "").strip()

BASE_URL = "https://dashboard.katabump.com"

# ==================== 通知模块（仅 ntfy）====================
def send_ntfy(status_icon: str, status_text: str):
    """发送 ntfy 通知"""
    if not NTFY_TOPIC:
        print("ℹ️ 未配置 NTFY_TOPIC，跳过 ntfy 推送。")
        return
    try:
        # 邮箱脱敏
        if '@' in EMAIL:
            name, domain = EMAIL.split('@', 1)
            if len(name) > 4:
                masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
            else:
                masked_email = f"{name}@{domain}"
        else:
            masked_email = (EMAIL[:2] + '****') if EMAIL else "未知"

        # 北京时间
        local_time = time.gmtime(time.time() + 8 * 3600)
        current_time_str = time.strftime("%Y-%m-%d %H:%M:%S", local_time)

        message = (
            f"{status_icon} {status_text}\n"
            f"👤 账户: {masked_email}\n"
            f"⏱️ 时间: {current_time_str}"
        )

        r = requests.post(
            "https://ntfy.sh/",
            json={
                "topic": NTFY_TOPIC,
                "title": "KataBump 续期通知",
                "message": message,
                "priority": 4 if "成功" in status_text or "✅" in status_icon else 3,
            },
            timeout=10
        )
        r.raise_for_status()
        print("📩 ntfy 通知发送成功！")
    except Exception as e:
        print(f"⚠️ ntfy 通知发送失败: {type(e).__name__}: {e}")


# ==================== 页面 JS 脚本 ====================
_EXPAND_JS = """
(function() {
    var ts = document.querySelector('input[name="cf-turnstile-response"]');
    if (!ts) return 'no-turnstile';
    var el = ts;
    for (var i = 0; i < 20; i++) {
        el = el.parentElement;
        if (!el) break;
        var s = window.getComputedStyle(el);
        if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
            el.style.overflow = 'visible';
        el.style.minWidth = 'max-content';
    }
    document.querySelectorAll('iframe').forEach(function(f){
        if (f.src && f.src.includes('challenges.cloudflare.com')) {
            f.style.width = '300px';
            f.style.height = '65px';
            f.style.minWidth = '300px';
            f.style.visibility = 'visible';
            f.style.opacity = '1';
        }
    });
    return 'done';
})()
"""

_EXISTS_JS = """
(function(){
    return document.querySelector('input[name="cf-turnstile-response"]') !== null;
})()
"""

_SOLVED_JS = """
(function(){
    var i = document.querySelector('input[name="cf-turnstile-response"]');
    return !!(i && i.value && i.value.length > 20);
})()
"""

_WININFO_JS = """
(function(){
    return {
        sx: window.screenX || 0,
        sy: window.screenY || 0,
        oh: window.outerHeight,
        ih: window.innerHeight
    };
})()
"""

_ALTCHA_EXPAND_JS = """
(function() {
    var modal = document.querySelector('div.modal.show') || document;
    var iframes = modal.querySelectorAll('iframe');
    for (var i = 0; i < iframes.length; i++) {
        var r = iframes[i].getBoundingClientRect();
        if (r.width > 0 && r.height > 0) {
            iframes[i].style.width  = '300px';
            iframes[i].style.height = '150px';
            iframes[i].style.minWidth  = '300px';
            iframes[i].style.minHeight = '150px';
            iframes[i].style.visibility = 'visible';
            iframes[i].style.opacity = '1';
            var el = iframes[i];
            for (var j = 0; j < 10; j++) {
                el = el.parentElement;
                if (!el) break;
                el.style.overflow = 'visible';
            }
            var r2 = iframes[i].getBoundingClientRect();
            return { cx: Math.round(r2.x + 30), cy: Math.round(r2.y + r2.height / 2) };
        }
    }
    return null;
})()
"""

_ALTCHA_SOLVED_JS = """
(function(){
    var modal = document.querySelector('div.modal.show') || document;
    var inputs = modal.querySelectorAll('input[type="hidden"]');
    for (var i = 0; i < inputs.length; i++) {
        var n = (inputs[i].name || '').toLowerCase();
        if ((n.includes('altcha') || n.includes('captcha')) &&
            inputs[i].value && inputs[i].value.length > 20) return true;
    }
    var cbs = modal.querySelectorAll('input[type="checkbox"]');
    for (var j = 0; j < cbs.length; j++) {
        if (cbs[j].disabled) return true;
    }
    var w = modal.querySelector('[data-state="verified"],.altcha--verified,.altcha-verified');
    if (w) return true;
    return false;
})()
"""


# ==================== 工具函数 ====================
def js_fill_input(sb, selector: str, text: str):
    """通过原生 setter 填充输入框，绕过 React 等框架监听"""
    safe_text = text.replace('\\', '\\\\').replace('"', '\\"')
    sb.execute_script(f"""
    (function(){{
        var el = document.querySelector('{selector}');
        if (!el) return;
        var nativeInputValueSetter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, "value").set;
        if (nativeInputValueSetter) {{
            nativeInputValueSetter.call(el, "{safe_text}");
        }} else {{
            el.value = "{safe_text}";
        }}
        el.dispatchEvent(new Event('input', {{ bubbles: true }}));
        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()
    """)


def _activate_window():
    """尝试激活 Chrome 窗口（xdotool）"""
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", cls],
                capture_output=True, text=True, timeout=3
            )
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(
                    ["xdotool", "windowactivate", "--sync", wids[0]],
                    timeout=3, stderr=subprocess.DEVNULL
                )
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(
            ["xdotool", "getactivewindow", "windowactivate"],
            timeout=3, stderr=subprocess.DEVNULL
        )
    except Exception:
        pass


# ==================== Turnstile 处理（增强版）====================
def handle_turnstile(sb) -> bool:
    """更健壮的 Cloudflare Turnstile 处理"""
    print("🔍 处理 Cloudflare Turnstile 验证...")
    time.sleep(2)

    # 已静默通过？
    if sb.execute_script(_SOLVED_JS):
        print("✅ 已静默通过")
        return True

    # 强制展开并显示验证框
    for _ in range(4):
        try:
            sb.execute_script(_EXPAND_JS)
        except Exception:
            pass
        time.sleep(0.4)

    # 确保 iframe 可见并滚动到中间
    try:
        sb.execute_script("""
            var iframe = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
            if (iframe) {
                iframe.scrollIntoView({block: 'center'});
                iframe.style.width = '300px';
                iframe.style.height = '65px';
                iframe.style.visibility = 'visible';
                iframe.style.opacity = '1';
            }
        """)
    except Exception:
        pass

    for attempt in range(8):  # 增加到 8 次
        if sb.execute_script(_SOLVED_JS):
            print(f"✅ Turnstile 通过（第 {attempt} 次尝试）")
            return True

        print(f"🖱️ 第 {attempt + 1} 次尝试解决 Turnstile...")

        # 模拟人类鼠标移动（降低被检测概率）
        try:
            sb.execute_script("""
                var e = new MouseEvent('mousemove', {
                    clientX: Math.random() * 800 + 100,
                    clientY: Math.random() * 400 + 100,
                    bubbles: true
                });
                document.dispatchEvent(e);
            """)
            time.sleep(random.uniform(0.3, 0.8))
        except Exception:
            pass

        # 主方法
        try:
            sb.uc_gui_click_captcha()
        except Exception as e:
            print(f"  ⚠️ uc_gui_click_captcha 异常: {e}")

        # 备用方法（新版本 SeleniumBase 支持）
        try:
            if hasattr(sb, "uc_gui_handle_captcha"):
                sb.uc_gui_handle_captcha()
        except Exception:
            pass

        # 等待更长时间（最多约 10 秒）
        for _ in range(20):
            time.sleep(0.5)
            if sb.execute_script(_SOLVED_JS):
                print(f"✅ Turnstile 通过（第 {attempt + 1} 次尝试）")
                return True

        # 调试截图（可选，方便排查）
        try:
            sb.save_screenshot(f"turnstile_attempt_{attempt + 1}.png")
        except Exception:
            pass

        print(f"⚠️ 第 {attempt + 1} 次未通过，重试...")
        time.sleep(1.5)

    print("❌ Turnstile 多次尝试均失败")
    return False


# ==================== 登录 ====================
def login(sb) -> bool:
    if not EMAIL or not PASSWORD:
        print("❌ 未读取到 KATABUMP_EMAIL 或 KATABUMP_PASSWORD，请检查环境变量 / Secrets")
        return False

    print(f"🌐 打开登录页面: {BASE_URL}/auth/login")
    sb.uc_open_with_reconnect(BASE_URL + "/auth/login", reconnect_time=10)
    time.sleep(12)  # 增加初始等待时间

    # 等待 Cloudflare 初始验证通过
    print("⏳ 等待 Cloudflare 验证通过...")
    cf_passed = False
    for i in range(30):
        page_src = (sb.get_page_source() or "").lower()
        if 'input[type="email"]' in page_src or 'name="email"' in page_src or 'type="email"' in page_src:
            cf_passed = True
            print(f"✅ Cloudflare 验证已通过（{i+1}s）")
            break
        time.sleep(1)
    if not cf_passed:
        print("⚠️ Cloudflare 验证可能未通过，继续尝试...")

    # 等待登录表单出现
    try:
        sb.wait_for_element('input[type="email"]', timeout=15)
    except Exception:
        try:
            sb.wait_for_element('input[type="Email"]', timeout=5)
        except Exception:
            print("❌ 页面未加载出登录表单")
            print(f"  当前 URL: {sb.get_current_url()}")
            print(f"  当前标题: {sb.get_title() or ''}")
            sb.save_screenshot("login_load_fail.png")
            return False

    # 关闭可能的 Cookie 弹窗
    print("🍪 关闭可能的 Cookie 弹窗...")
    try:
        for btn in sb.find_elements("button"):
            txt = (btn.text or "").lower()
            if "accept" in txt or "同意" in txt or "accept all" in txt:
                btn.click()
                time.sleep(0.5)
                break
    except Exception:
        pass

    # 等待 Turnstile 出现
    print("⏳ 等待 Turnstile 验证框出现...")
    ts_found = False
    for i in range(12):
        if sb.execute_script(_EXISTS_JS):
            ts_found = True
            print(f"✅ 检测到 Turnstile（{i+1}s）")
            break
        time.sleep(1)

    if ts_found:
        if not handle_turnstile(sb):
            print("❌ 登录界面的 Turnstile 验证失败")
            sb.save_screenshot("login_turnstile_fail.png")
            return False
    else:
        print("ℹ️ 未检测到 Turnstile，继续尝试登录")

    # 填写账号密码
    print("📧 填写邮箱和密码...")
    try:
        sb.type('input[type="email"]', EMAIL)
        sb.type('input[type="password"]', PASSWORD)
    except Exception:
        # 兜底用 JS 填充
        js_fill_input(sb, 'input[type="email"]', EMAIL)
        js_fill_input(sb, 'input[type="password"]', PASSWORD)

    time.sleep(1)
    lengths = [
        len(sb.get_attribute(f'input[type="{t}"]', "value") or "")
        for t in ("email", "password")
    ]
    print(f"🔎 输入框字符数（邮箱, 密码）: {lengths}")
    if 0 in lengths:
        print("❌ 输入框仍为空，尝试 JS 再次填充")
        js_fill_input(sb, 'input[type="email"]', EMAIL)
        js_fill_input(sb, 'input[type="password"]', PASSWORD)
        time.sleep(0.5)

    # 提交
    print("🖱️ 回车提交表单...")
    try:
        sb.press_keys('input[type="password"]', '\n')
    except Exception:
        # 兜底点击 Login 按钮
        try:
            sb.click('button[type="submit"]')
        except Exception:
            sb.execute_script("""
                var btn = document.querySelector('button[type="submit"]') ||
                          document.querySelector('button.btn-primary') ||
                          Array.from(document.querySelectorAll('button')).find(b => /login/i.test(b.textContent));
                if (btn) btn.click();
            """)

    # 等待跳转
    print("⏳ 等待登录跳转...")
    for _ in range(15):
        time.sleep(1)
        cur_url = sb.get_current_url().split('?')[0].lower()
        page_title = (sb.get_title() or "").lower()
        if cur_url.startswith(f"{BASE_URL}/dashboard") or "dashboard | katabump" in page_title:
            break

    cur_url = sb.get_current_url().split('?')[0].lower()
    page_title = (sb.get_title() or "").lower()
    if cur_url.startswith(f"{BASE_URL}/dashboard") or "dashboard | katabump" in page_title:
        print(f"✅ 登录成功！(URL: {sb.get_current_url()}, Title: {sb.get_title()})")
        return True

    print(f"❌ 登录失败，页面未跳转到账户页。(URL: {sb.get_current_url()}, Title: {sb.get_title()})")
    sb.save_screenshot("login_failed.png")
    return False


# ==================== 续期相关 ====================
def _read_alert(sb) -> str:
    """读取可见的提示框文字，忽略固定警告"""
    time.sleep(2)
    texts = []
    for el in sb.find_visible_elements("div.alert"):
        t = (el.text or "").strip()
        if t and "changing the server type" not in t.lower():
            texts.append(t)
    return " | ".join(texts)


def _goto_server_detail(sb) -> bool:
    """进入服务器详情页"""
    print("\n🖥️  正在进入服务器续期页...")
    time.sleep(5)

    selectors = [
        'a[href*="/servers/edit?id="]',
        'td a[href*="/servers/edit"]',
        'table a[href*="/servers/edit"]',
        'table td a',
    ]

    see_link = None
    for sel in selectors:
        try:
            see_link = sb.find_element(sel, timeout=8)
            print(f"✅ 通过选择器找到链接: {sel}")
            break
        except Exception:
            continue

    if see_link is None:
        print("⚠️ 选择器未命中，尝试文本匹配...")
        try:
            for a in sb.find_elements("a"):
                if (a.text or "").strip().lower() == "see":
                    see_link = a
                    print("✅ 通过文本 'See' 找到链接")
                    break
        except Exception:
            pass

    if see_link is None:
        cur_url = sb.get_current_url()
        title = sb.get_title() or ""
        print("❌ 未找到 'See' 链接")
        print(f"当前 URL: {cur_url}")
        print(f"页面标题: {title}")
        try:
            links = sb.find_elements("a")
            print(f"     页面共 {len(links)} 个链接:")
            for a in links[:20]:
                href = a.get_attribute("href") or ""
                txt = (a.text or "").strip()[:30]
                if href:
                    print(f"       - [{txt}] -> {href}")
        except Exception:
            pass
        sb.save_screenshot("servers_page_fail.png")
        return False

    print("🖱️  点击 'See' 进入服务器详情页...")
    see_link.click()
    time.sleep(5)
    print(f"📄 当前页面: {sb.get_current_url()}")
    return True


def _open_renew_modal(sb) -> bool:
    """打开续期模态框"""
    print("\n🔄 查找 Renew 按钮...")
    try:
        renew_btn = sb.find_element('button[data-bs-target="#renew-modal"]', timeout=10)
    except Exception:
        try:
            renew_btn = sb.find_element('button.btn.btn-outline-primary', timeout=5)
        except Exception:
            print("❌ 未找到 Renew 按钮")
            return False

    sb.execute_script("""
        (function(){
            var btn = document.querySelector('button[data-bs-target="#renew-modal"]')
                     || document.querySelector('button.btn.btn-outline-primary');
            if (btn) btn.scrollIntoView({behavior:'smooth',block:'center'});
        })()
    """)
    time.sleep(0.8)
    renew_btn.click()
    print("🖱️ 已点击 Renew 按钮，等待确认框...")
    time.sleep(3)

    try:
        sb.find_element('div.modal.show', timeout=5)
        print("✅ Renew 模态框已弹出")
        return True
    except Exception:
        print("⚠️ 模态框未弹出")
        return False


def _submit_renew(sb):
    """点击模态框内的 Renew 提交按钮"""
    print("🖱️  点击模态框中的 Renew 按钮...")
    try:
        submit = sb.find_element('div.modal-footer button.btn.btn-primary', timeout=10)
        submit.click()
    except Exception:
        sb.execute_script("""
            (function(){
                var modal = document.querySelector('div.modal.show');
                if (!modal) return;
                var btns = modal.querySelectorAll('button');
                for (var i = 0; i < btns.length; i++) {
                    if (/renew/i.test(btns[i].textContent)) {
                        btns[i].click();
                        return;
                    }
                }
            })()
        """)

    for i in range(120):
        time.sleep(1)
        if not sb.is_element_present("div.modal.show"):
            print(f"✅ 弹窗已关闭（{i+1}s）")
            break
    else:
        print("⚠️ 等待 120 秒后弹窗仍未关闭，验证可能卡住")
        try:
            html = sb.execute_script(
                "return document.querySelector('div.modal.show')?.outerHTML || '';"
            ) or ""
            html = re.sub(r'value="[^"]*"', 'value="***"', html)
            print(f"🧩 弹窗结构: {html[:3000]}")
        except Exception:
            pass
    time.sleep(5)


def _read_expiry(sb) -> str:
    """读取详情页的到期日期"""
    text = sb.get_text("body") or ""
    m = re.search(r"Expiry\s*:?\s*(\d{4}-\d{2}-\d{2})", text, re.I)
    return m.group(1) if m else ""


def renew_server(sb) -> bool:
    """执行续期流程，返回是否成功（或确实未到时间）"""
    print("\n开始自动续期流程")
    if not _goto_server_detail(sb):
        return False

    before = _read_expiry(sb)
    print(f"📅 续期前到期日: {before or '读取失败'}")
    if "suspended" in (sb.get_text("body") or "").lower():
        print("⚠️ 页面出现 suspended 字样，可能需要在控制台手动恢复")

    if not _open_renew_modal(sb):
        send_ntfy("❌", "未能打开续期弹窗")
        return False

    _submit_renew(sb)
    alert = _read_alert(sb)
    print(f"📩 页面提示: {alert or '无'}")
    sb.save_screenshot("after_submit.png")

    sb.refresh()
    time.sleep(5)
    after = _read_expiry(sb)
    print(f"📅 续期后到期日: {after or '读取失败'}")

    if before and after and after > before:
        send_ntfy("✅", f"续期成功，到期日 {after}")
        return True
    if "can't renew" in (alert or "").lower():
        send_ntfy("⏳", "未到续期时间")
        return True

    send_ntfy("❌", "续期未生效，请查看日志和截图")
    return False


# ==================== 主入口 ====================
def main():
    print("#" * 30)
    print("   katabump 自动登录续期")
    print("#" * 30)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    proxy_str = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1081"

    sb_kwargs = {
        "uc": True,
        "headless": False,
        "uc_cdp_events": True,
        "agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "chromium_arg": (
            "--disable-blink-features=AutomationControlled "
            "--no-first-run --no-default-browser-check"
        ),
    }

    if IS_PROXY:
        print(f"🔗 挂载代理: {proxy_str}")
        sb_kwargs["proxy"] = proxy_str
    else:
        print("🌐 未使用代理，直连访问")

    print("🚀 启动浏览器...")
    with SB(**sb_kwargs) as sb:
        # 打印当前出口 IP
        try:
            sb.open("https://api.ip.sb/ip")
            time.sleep(2)
            print(f"📍 当前出口IP: {sb.get_text('body').strip()}")
        except Exception:
            pass

        ok = False
        try:
            if login(sb):
                ok = renew_server(sb)
            else:
                print("\n❌ 登录失败")
                send_ntfy("❌", "登录失败")
        finally:
            try:
                sb.save_screenshot("final.png")
            except Exception:
                pass

    print("🏁 结果: " + ("正常" if ok else "失败"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
