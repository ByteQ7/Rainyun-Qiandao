import atexit
import logging
import os
import random
import shutil
import socket
import time
import sys
import threading
import json
import hashlib
import re
import subprocess
from datetime import datetime, timedelta

IS_LINUX = sys.platform.startswith("linux")

selenium_modules = None

def import_selenium_modules():
    global selenium_modules
    if selenium_modules is None:
        from selenium import webdriver
        from selenium.webdriver import ActionChains
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.chrome.webdriver import WebDriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.wait import WebDriverWait
        from selenium.common import TimeoutException
        
        selenium_modules = {
            'webdriver': webdriver,
            'ActionChains': ActionChains,
            'Options': Options,
            'Service': Service,
            'WebDriver': WebDriver,
            'By': By,
            'EC': EC,
            'WebDriverWait': WebDriverWait,
            'TimeoutException': TimeoutException
        }
    return selenium_modules

def unload_selenium_modules():
    global selenium_modules
    if selenium_modules is not None:
        modules_to_remove = [
            'selenium',
            'selenium.webdriver',
            'selenium.webdriver.chrome',
            'selenium.webdriver.chrome.options',
            'selenium.webdriver.chrome.service',
            'selenium.webdriver.chrome.webdriver',
            'selenium.webdriver.common',
            'selenium.webdriver.common.by',
            'selenium.webdriver.support',
            'selenium.webdriver.support.expected_conditions',
            'selenium.webdriver.support.wait',
            'selenium.common'
        ]
        
        for module in modules_to_remove:
            if module in sys.modules:
                del sys.modules[module]
        
        selenium_modules = None

def setup_sigchld_handler():
    import signal
    
    def sigchld_handler(signum, frame):
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
                if pid == 0:
                    break
            except ChildProcessError:
                break
            except Exception:
                break
    
    if os.name == 'posix':
        signal.signal(signal.SIGCHLD, sigchld_handler)
        logger.info("已设置子进程自动回收机制")

def cleanup_zombie_processes():
    try:
        if os.name == 'posix':
            try:
                result = subprocess.run(['pgrep', '-f', 'chrome|chromedriver'], 
                                      capture_output=True, text=True, timeout=5)
                if result.stdout:
                    pids = result.stdout.strip().split('\n')
                    zombie_count = 0
                    
                    for pid in pids:
                        if pid:
                            try:
                                stat_result = subprocess.run(['ps', '-p', pid, '-o', 'stat='], 
                                                           capture_output=True, text=True, timeout=2)
                                if 'Z' in stat_result.stdout:
                                    zombie_count += 1
                            except:
                                pass
                    
                    if zombie_count > 0:
                        logger.info(f"检测到 {zombie_count} 个僵尸进程")
                        subprocess.run(['pkill', '-9', '-f', 'chrome.*--type='], 
                                     timeout=5, stderr=subprocess.DEVNULL)
            except:
                pass
    except Exception as e:
        logger.debug(f"僵尸进程清理失败: {e}")

_xvfb_lock = threading.Lock()
_xvfb_process = None


def stop_virtual_display():
    """退出时关闭脚本拉起的 Xvfb。"""
    global _xvfb_process
    proc = _xvfb_process
    _xvfb_process = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _display_is_usable():
    """判断当前 DISPLAY 是否真的可连接（DISPLAY 变量存在不代表 X server 还活着）。"""
    display = os.environ.get("DISPLAY") or ""
    if not display:
        return False
    match = re.match(r"^(?:unix)?:(\d+)", display)
    if not match:
        # 远程/主机名形式的 DISPLAY，无法本地探测，交给 Chrome 处理
        return True
    sock_file = f"/tmp/.X11-unix/X{match.group(1)}"
    if not os.path.exists(sock_file):
        return False
    try:
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        probe.connect(sock_file)
        probe.close()
        return True
    except Exception:
        return False


def ensure_virtual_display():
    """Linux 下确保存在可用显示服务。

    新版 Cap 人机验证会采集浏览器环境（screen 尺寸、(pointer: fine)、outerWidth 等），
    无头浏览器会被判定为自动化环境（instr_blocked / automated_browser_detected），
    因此 Linux 上优先用 Xvfb 虚拟显示跑有头 Chrome。
    """
    if not IS_LINUX:
        return True
    if os.environ.get("DISPLAY"):
        if _display_is_usable():
            logger.info(f"使用现有显示服务 DISPLAY={os.environ.get('DISPLAY')}")
            return True
        logger.warning(f"DISPLAY={os.environ.get('DISPLAY')} 不可用，改用 Xvfb")
        os.environ.pop("DISPLAY", None)

    xvfb = shutil.which("Xvfb")
    if not xvfb:
        return False

    global _xvfb_process
    with _xvfb_lock:
        if _xvfb_process is not None and _xvfb_process.poll() is None:
            return bool(os.environ.get("DISPLAY"))
        for num in range(99, 120):
            lock_file = f"/tmp/.X{num}-lock"
            sock_file = f"/tmp/.X11-unix/X{num}"
            if os.path.exists(lock_file) or os.path.exists(sock_file):
                continue
            try:
                proc = subprocess.Popen(
                    [xvfb, f":{num}", "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                logger.warning(f"启动 Xvfb 失败: {e}")
                return False
            for _ in range(100):
                if os.path.exists(sock_file) or proc.poll() is not None:
                    break
                time.sleep(0.05)
            if proc.poll() is None and os.path.exists(sock_file):
                _xvfb_process = proc
                os.environ["DISPLAY"] = f":{num}"
                atexit.register(stop_virtual_display)
                logger.info(f"已启动 Xvfb 虚拟显示 :{num}（1920x1080x24）")
                return True
            try:
                proc.terminate()
            except Exception:
                pass
        return False


# 新版 Cap 人机验证会扫描 window/document/navigator 上的自动化痕迹，
# ChromeDriver 注入的 cdc_* 变量会被直接判定为自动化环境（instr_blocked）。
CHROME_AUTOMATION_ARTIFACTS_JS = r"""
(function () {
    try {
        var suspicious = /^(cdc_|\$cdc_|wdc_|\$wdc_|__webdriver_|__driver_|__selenium_|__fxdriver_|_Selenium_|domAutomation)/;
        var clean = function (target) {
            try {
                Object.getOwnPropertyNames(target).forEach(function (name) {
                    if (suspicious.test(name)) {
                        try { delete target[name]; } catch (err) {}
                    }
                });
            } catch (err) {}
        };
        clean(window);
        clean(document);
        clean(navigator);
        try { clean(document.documentElement); } catch (err) {}
    } catch (err) {}
})();
"""

def get_chromedriver_path():
    """按 CHROMEDRIVER_PATH 环境变量或常见系统路径查找 ChromeDriver。

    优先级：CHROMEDRIVER_PATH（文件路径或命令名） > /usr/bin/chromedriver。
    返回 None 时交给 Selenium Manager 自动管理。
    """
    candidate = (os.getenv("CHROMEDRIVER_PATH") or "").strip()
    if candidate:
        if os.path.exists(candidate):
            return candidate
        found = shutil.which(candidate)
        if found:
            return found
        logger.warning(f"CHROMEDRIVER_PATH 指向的 ChromeDriver 不存在: {candidate}")
    system_path = "/usr/bin/chromedriver"
    if os.path.exists(system_path):
        return system_path
    return None


def init_selenium(account_id: str, proxy: str = None):
    modules = import_selenium_modules()
    webdriver = modules['webdriver']
    Options = modules['Options']
    Service = modules['Service']
    
    ops = Options()
    ops.add_argument("--no-sandbox")
    ops.add_argument("--disable-dev-shm-usage")
    ops.add_argument("--disable-extensions")
    ops.add_argument("--disable-plugins")
    
    if proxy:
        ops.add_argument(f"--proxy-server=http://{proxy}")
        logger.info(f"浏览器已配置代理: {proxy}")
    
    if debug:
        ops.add_experimental_option("detach", True)
    
    # 关闭 ChromeDriver 默认追加的 --enable-automation 开关，并关闭 Blink 的自动化标记，
    # 使 navigator.webdriver 原生返回 false（不再用 JS 覆盖，覆盖会留下可被检测的 own property）
    ops.add_argument("--disable-blink-features=AutomationControlled")
    ops.add_experimental_option("excludeSwitches", ["enable-automation"])
    ops.add_experimental_option("useAutomationExtension", False)

    ops.add_argument("--window-size=1920,1080")
    # 默认 normal 策略要等全部资源加载完，境外网络下慢资源挂起会让 driver.get 长时间阻塞
    ops.page_load_strategy = "eager"
    
    # 新版 Cap 人机验证通过 screen 尺寸、(pointer: fine)、outerWidth 等环境信号区分无头浏览器：
    # Linux/容器/CI 下用 Xvfb 虚拟显示跑有头 Chrome，找不到 Xvfb 才回退无头模式；
    # Windows/macOS 本地有桌面，直接有头运行。HEADLESS=true 可强制无头（不推荐）。
    force_headless = os.getenv("HEADLESS", "").strip().lower() in ("1", "true", "yes", "on")
    if force_headless:
        logger.warning("HEADLESS=true：强制无头模式，Cap 人机验证可能将环境判定为自动化")
    elif IS_LINUX and not ensure_virtual_display():
        logger.warning("未找到 Xvfb/显示服务，回退无头模式；Cap 人机验证可能被判定为自动化环境")
        logger.warning("Debian/Ubuntu 可执行: sudo apt-get install -y xvfb")
        force_headless = True

    if force_headless:
        ops.add_argument("--headless")
        ops.add_argument("--disable-gpu")
    else:
        logger.info("使用有头 Chrome")
        # CI/容器通常没有 GPU：显式使用 SwiftShader 软件渲染，避免 WebGL 初始化失败
        if IS_LINUX and not os.path.exists("/dev/dri"):
            logger.info("未检测到 GPU（/dev/dri），使用 SwiftShader 软件渲染")
            ops.add_argument("--disable-gpu")
            ops.add_argument("--use-angle=swiftshader")

    if IS_LINUX:
        chromedriver_path = get_chromedriver_path()
        if chromedriver_path:
            logger.info(f"使用 ChromeDriver: {chromedriver_path}")
            service = Service(chromedriver_path)
        else:
            logger.info("使用 Selenium Manager 自动管理 ChromeDriver")
            service = Service()
    else:
        service = Service()

    driver = webdriver.Chrome(service=service, options=ops)
    # 超过该时长未完成加载则抛出可捕获的 TimeoutException，而不是等到客户端 120s 读超时崩溃
    driver.set_page_load_timeout(60)
    # 删除 ChromeDriver 注入的 cdc_* 等自动化全局变量（对所有新建文档/iframe 生效）
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": CHROME_AUTOMATION_ARTIFACTS_JS},
        )
    except Exception as e:
        logger.warning(f"注入自动化痕迹清理脚本失败: {e}")
    return driver

def dismiss_modal_confirm(driver, timeout):
    modules = import_selenium_modules()
    WebDriverWait = modules['WebDriverWait']
    EC = modules['EC']
    By = modules['By']
    TimeoutException = modules['TimeoutException']

    wait = WebDriverWait(driver, min(timeout, 5))
    try:
        confirm = wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//footer[contains(@id,'modal') and contains(@id,'footer')]//button[contains(normalize-space(.), '确认')]")
            )
        )
        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", confirm)
        except Exception:
            pass
        time.sleep(0.2)
        confirm.click()
        logger.info("已关闭弹窗：确认")
        time.sleep(0.5)
        return True
    except TimeoutException:
        return False
    except Exception:
        try:
            confirm = driver.find_element(By.XPATH, "//button[contains(normalize-space(.), '确认') and contains(@class,'btn')]")
            driver.execute_script("arguments[0].click();", confirm)
            logger.info("已关闭弹窗：确认")
            time.sleep(0.5)
            return True
        except Exception:
            return False

CAP_PROBE_JS = r"""
if (!window.__rainyunCapProbe) {
    window.__rainyunCapProbe = { events: [] };
    const hook = function () {
        const widget = document.querySelector('cap-widget');
        if (!widget || widget.__rainyunHooked) return;
        widget.__rainyunHooked = true;
        widget.addEventListener('solve', function (e) {
            const token = e && e.detail ? e.detail.token : null;
            window.__rainyunCapProbe.events.push({ type: 'solve', token: token ? String(token).slice(0, 24) : null });
        });
        widget.addEventListener('error', function (e) {
            const detail = (e && e.detail) || {};
            window.__rainyunCapProbe.events.push({ type: 'error', code: detail.code || null, message: detail.message || null });
        });
    };
    hook();
    try { new MutationObserver(hook).observe(document.body, { childList: true, subtree: true }); } catch (err) {}
}
return true;
"""

CAP_STATE_JS = r"""
const result = { dialog: false, widget: false, state: null, label: null, token: null, events: [] };
document.querySelectorAll('.cap-captcha-dialog').forEach(function (dialog) {
    const rect = dialog.getBoundingClientRect();
    const style = window.getComputedStyle(dialog);
    if (rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden') {
        result.dialog = true;
    }
});
const widget = document.querySelector('cap-widget');
if (widget) {
    result.widget = true;
    result.token = widget.token || null;
    const root = widget.shadowRoot;
    if (root) {
        const captcha = root.querySelector('.captcha');
        result.state = captcha ? captcha.getAttribute('data-state') : null;
        const active = root.querySelector('.label.active');
        result.label = active ? (active.textContent || '').trim() : null;
    }
}
const probe = window.__rainyunCapProbe;
if (probe && probe.events) result.events = probe.events.slice(-6);
return result;
"""

CAP_CLICK_JS = r"""
const widget = document.querySelector('cap-widget');
if (!widget) return 'no-widget';
const root = widget.shadowRoot;
if (root) {
    const trigger = root.querySelector('.captcha-trigger');
    if (trigger) {
        if (trigger.hasAttribute('disabled')) return 'disabled';
        try {
            trigger.click();
        } catch (e) {
            trigger.dispatchEvent(new MouseEvent('click', { bubbles: true, composed: true, cancelable: true }));
        }
        return 'clicked';
    }
}
if (typeof widget.solve === 'function') {
    try { widget.solve(); return 'solve-called'; } catch (e) { return 'solve-error'; }
}
return 'no-trigger';
"""

TOAST_JS = r"""
const out = [];
document.querySelectorAll('.b-toast, .toast').forEach(function (node) {
    const text = (node.textContent || '').replace(/\s+/g, ' ').trim();
    if (!text) return;
    const rect = node.getBoundingClientRect();
    const style = window.getComputedStyle(node);
    if (rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden') {
        out.push(text);
    }
});
return out.slice(-4);
"""

CHECKIN_STATE_JS = r"""
const statusEl = document.querySelector('.daily-check-in__status');
const cardEl = document.querySelector('button.daily-check-in-task');
const modalEl = document.querySelector('.daily-check-in-modal .daily-check-in');
return {
    status: statusEl ? (statusEl.textContent || '').trim() : '',
    card: cardEl ? (cardEl.textContent || '').replace(/\s+/g, ' ').trim() : '',
    modal: !!modalEl
};
"""

CAP_ERROR_HINTS = {
    'instr_timeout': '浏览器环境校验超时（通常是反检测脚本篡改了 iframe/contentWindow 导致）',
    'instr_blocked': '浏览器环境被判定为自动化程序（无头浏览器/自动化痕迹，见 README 人机验证章节）',
    'instr_natives_tampered': '浏览器原生函数被篡改（反检测脚本导致）',
    'instr_csp_blocked': '页面安全策略拦截了验证组件',
    'instr_script_failed': '验证脚本执行失败',
    'network_error': '验证服务网络异常',
    'solve_failed': '验证挑战计算失败',
    'invalid_solution': '验证结果无效（服务器判定环境风险或不认可验证数据）',
    'redeem_failed': '验证结果提交失败',
    'challenge_parse_error': '验证挑战解析失败',
    'aborted': '验证被中断',
}

TOAST_FAILURE_KEYWORDS = ('失败', '错误', '重试', '异常', '频繁', '超过', '无法', '超时')


def find_visible_cap_dialogs(driver):
    """返回当前可见的 Cap 人机验证弹窗"""
    modules = import_selenium_modules()
    By = modules['By']

    try:
        dialogs = driver.find_elements(By.CSS_SELECTOR, ".cap-captcha-dialog")
    except Exception:
        return []

    visible = []
    for dialog in dialogs:
        try:
            if dialog.is_displayed():
                visible.append(dialog)
        except Exception:
            continue
    return visible


def install_cap_probe(driver, reset=False):
    """在页面里挂上 Cap 组件的 solve/error 监听（可重复调用）"""
    try:
        if reset:
            driver.execute_script("if (window.__rainyunCapProbe) { window.__rainyunCapProbe.events = []; }")
        driver.execute_script(CAP_PROBE_JS)
        return True
    except Exception:
        return False


def read_cap_state(driver):
    try:
        state = driver.execute_script(CAP_STATE_JS)
    except Exception:
        return None
    if not isinstance(state, dict):
        return None
    return state


def read_toasts(driver):
    try:
        toasts = driver.execute_script(TOAST_JS)
    except Exception:
        return []
    return [str(item) for item in (toasts or []) if item]


def describe_cap_error(code, message=None):
    code = code or ''
    hint = CAP_ERROR_HINTS.get(code)
    if not hint and message:
        hint = str(message)[:80]
    if not hint:
        hint = '未知错误'
    return f"人机验证失败：{hint}（{code or 'unknown'}）"


CAP_TRIGGER_JS = r"""
const widget = document.querySelector('cap-widget');
if (!widget) return null;
const root = widget.shadowRoot;
if (!root) return null;
const trigger = root.querySelector('.captcha-trigger');
if (!trigger || trigger.hasAttribute('disabled')) return null;
return trigger;
"""


CAP_SOLVE_JS = r"""
const widget = document.querySelector('cap-widget');
if (!widget) return 'no-widget';
if (typeof widget.solve === 'function') {
    try {
        const p = widget.solve();
        if (p && typeof p.catch === 'function') p.catch(function () {});
        return 'solve-called';
    } catch (e) {
        return 'solve-error';
    }
}
return 'no-solve';
"""


def trigger_cap_captcha(driver):
    """触发 Cap 验证。

    优先直接调用组件公开的 solve() 方法：它和点击触发按钮走同一条内部流程，
    但不会产生点击事件。服务端会做交互行为校验，"呆板"的合成点击（无移动轨迹）
    会被判定为自动化交互（Blocked by interaction checks），无交互则不受该规则影响。
    solve() 不可用时才退回原生点击 / JS 点击。
    """
    try:
        result = driver.execute_script(CAP_SOLVE_JS)
        if result == 'solve-called':
            return result
    except Exception:
        pass

    try:
        trigger = driver.execute_script(CAP_TRIGGER_JS)
    except Exception:
        trigger = None
    if trigger is not None:
        try:
            try:
                driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", trigger)
            except Exception:
                pass
            time.sleep(0.2)
            trigger.click()
            return 'clicked-native'
        except Exception:
            pass
    try:
        return driver.execute_script(CAP_CLICK_JS)
    except Exception:
        return None


def solve_cap_captcha(driver, timeout=60, logger_adapter=None):
    """点击并等待 Cap 人机验证完成，返回 (是否通过, 结果描述)"""
    log = logger_adapter or logger
    started = time.time()
    install_cap_probe(driver, reset=True)

    # Cap 需要先跑完 instrumentation（约 2-3 秒）再计算 hashwx 挑战，
    # 2 核 CI 上整体可能接近 30 秒，给足余量
    deadline = started + min(max(int(timeout or 0), 45), 150)
    clicked_at = None
    click_logged = False
    no_widget_logged = False

    while time.time() < deadline:
        state = read_cap_state(driver)

        if state:
            for event in reversed(state.get('events') or []):
                if event.get('type') == 'solve':
                    return True, "人机验证已通过"
                if event.get('type') == 'error':
                    return False, describe_cap_error(event.get('code'), event.get('message'))

            if state.get('token'):
                return True, "人机验证已通过"

            if state.get('state') == 'error':
                return False, describe_cap_error(None, state.get('label'))

            if state.get('widget'):
                current_state = state.get('state') or ''
                if current_state in ('', 'idle') and (clicked_at is None or time.time() - clicked_at > 8):
                    result = trigger_cap_captcha(driver)
                    if result in ('clicked', 'solve-called', 'clicked-native', 'no-solve'):
                        clicked_at = time.time()
                        if not click_logged:
                            log.info("已触发人机验证，等待验证结果...")
                            click_logged = True
            elif not no_widget_logged and time.time() - started > 5:
                log.info("等待人机验证组件加载...")
                no_widget_logged = True

        time.sleep(0.4)

    state = read_cap_state(driver) or {}
    label = state.get('label') or ''
    return False, f"人机验证超时（{label or '组件无响应'}）"


def checkin_state(driver):
    try:
        state = driver.execute_script(CHECKIN_STATE_JS)
    except Exception:
        return None
    return state if isinstance(state, dict) else None


def checkin_succeeded(state):
    if not state:
        return False
    status = state.get('status') or ''
    card = state.get('card') or ''
    return ('已领取' in status) or ('明天再来' in status) or ('已完成' in card)


def pick_failure_toast(toasts, baseline):
    for text in reversed(toasts):
        if text in baseline:
            continue
        if any(keyword in text for keyword in TOAST_FAILURE_KEYWORDS):
            return text
    return None


def pick_success_toast(toasts, baseline):
    for text in reversed(toasts):
        if text in baseline:
            continue
        if '签到成功' in text or '已签到' in text or '已领取' in text:
            return text
    return None


def wait_login_captcha(driver, timeout):
    """登录后等待验证码出现，返回 'cap'、'tencent' 或 'none'"""
    modules = import_selenium_modules()
    By = modules['By']

    end_time = time.time() + min(timeout, 15)
    while time.time() < end_time:
        if "/auth/login" not in driver.current_url:
            return "none"
        try:
            for fr in driver.find_elements(By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']"):
                if fr.is_displayed():
                    return "tencent"
        except Exception:
            pass
        if find_visible_cap_dialogs(driver):
            return "cap"
        time.sleep(0.3)
    return "none"


def get_account_points(driver):
    """从页面缓存中读取账户积分"""
    try:
        points = driver.execute_script("""
            try {
                const raw = localStorage.getItem('user-data');
                if (!raw) return null;
                const data = JSON.parse(raw);
                if (!data) return null;
                const value = data.Points !== undefined && data.Points !== null
                    ? data.Points : data.points;
                const num = Number(value);
                return Number.isFinite(num) ? num : null;
            } catch (e) { return null; }
        """)
        return int(points) if points is not None else 0
    except Exception:
        return 0


def handle_daily_checkin(driver, logger_adapter, timeout):
    """执行新版每日签到（签到卡片 -> 奖励弹窗 -> 人机验证），返回 (是否成功, 结果描述)"""
    modules = import_selenium_modules()
    By = modules['By']
    EC = modules['EC']
    WebDriverWait = modules['WebDriverWait']
    TimeoutException = modules['TimeoutException']

    try:
        card = WebDriverWait(driver, 20).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "button.daily-check-in-task")))
    except TimeoutException:
        return False, "未找到每日签到入口"

    card_text = (card.text or "").strip()
    logger_adapter.info(f"每日签到入口: [{card_text}]")
    if "已完成" in card_text:
        return True, "今日已签到"

    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", card)
        time.sleep(0.3)
        card.click()
    except Exception:
        driver.execute_script("arguments[0].click();", card)

    try:
        WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, ".daily-check-in-modal .daily-check-in")))
    except TimeoutException:
        return False, "签到弹窗未出现"

    status_text = ""
    try:
        status_text = driver.find_element(By.CSS_SELECTOR, ".daily-check-in__status").text.strip()
    except Exception:
        pass
    logger_adapter.info(f"签到弹窗状态: [{status_text}]")
    if "明天再来" in status_text:
        return True, "今日已签到"

    rewards = driver.find_elements(By.CSS_SELECTOR, "button.daily-check-in__reward")
    if not rewards:
        return False, "未找到签到奖励选项"

    target = next((item for item in rewards if "积分" in (item.text or "")), rewards[0])
    if (target.get_attribute("disabled") or "").strip():
        return False, f"签到奖励不可选（{status_text or '状态未知'}）"

    reward_text = (target.text or "").strip().replace("\n", " ")
    logger_adapter.info(f"选择签到奖励: [{reward_text[:20]}]")

    # 先挂上 Cap 事件监听，再点击奖励，避免错过 solve/error 事件
    install_cap_probe(driver, reset=True)
    baseline_toasts = set(read_toasts(driver))
    try:
        target.click()
    except Exception:
        driver.execute_script("arguments[0].click();", target)

    deadline = time.time() + min(max(int(timeout or 0), 90), 180)
    cap_solved = False

    while time.time() < deadline:
        state = checkin_state(driver)
        if checkin_succeeded(state):
            return True, "签到成功"

        cap_state = read_cap_state(driver)
        if cap_state and cap_state.get('dialog') and not cap_solved:
            logger_adapter.info("检测到人机验证，正在自动完成...")
            remaining = max(30, int(deadline - time.time()))
            passed, reason = solve_cap_captcha(driver, timeout=min(60, remaining), logger_adapter=logger_adapter)
            if not passed:
                logger_adapter.error(reason)
                return False, reason
            cap_solved = True
            logger_adapter.info("人机验证已通过，等待签到结果...")
            continue

        new_toasts = read_toasts(driver)
        if pick_success_toast(new_toasts, baseline_toasts):
            return True, "签到成功"

        failure = pick_failure_toast(new_toasts, baseline_toasts)
        if failure:
            return False, f"签到失败：{failure[:60]}"

        time.sleep(0.4)

    return False, f"等待签到结果超时（{status_text or '状态未知'}）"

def save_cookies(driver, account_id):
    if not account_id:
        return
    os.makedirs("temp/cookies", exist_ok=True)
    account_hash = hashlib.md5(account_id.encode()).hexdigest()[:16]
    cookie_path = os.path.join("temp", "cookies", f"{account_hash}.json")
    
    try:
        cookies = driver.get_cookies()
        with open(cookie_path, 'w', encoding='utf-8') as f:
            json.dump(cookies, f, ensure_ascii=False)
        logger.info("Cookie 已保存到本地")
    except Exception as e:
        logger.warning(f"保存 Cookie 失败: {e}")

def load_cookies(driver, account_id):
    if not account_id:
        return False
    account_hash = hashlib.md5(account_id.encode()).hexdigest()[:16]
    cookie_path = os.path.join("temp", "cookies", f"{account_hash}.json")
    
    if not os.path.exists(cookie_path):
        logger.info("未找到本地 Cookie，将使用账号密码登录")
        return False
    
    try:
        with open(cookie_path, 'r', encoding='utf-8') as f:
            cookies = json.load(f)
        
        safe_get(driver, "https://app.rainyun.com/")
        time.sleep(1)
        
        for cookie in cookies:
            if 'expiry' in cookie:
                cookie['expiry'] = int(cookie['expiry'])
            try:
                driver.add_cookie(cookie)
            except Exception:
                pass
        
        logger.info("已加载本地 Cookie")
        return True
    except Exception as e:
        logger.warning(f"加载 Cookie 失败: {e}")
        return False

def process_captcha(driver, wait):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.wait import WebDriverWait
    from selenium.common.exceptions import TimeoutException
    import ICR
    
    try:
        wait.until(EC.presence_of_element_located((By.ID, "slideBg")))
    except TimeoutException:
        logger.info("未检测到可处理验证码内容，跳过验证码处理")
        return

    download_captcha_img(driver, wait)
    
    positions = ICR.find_part_positions("temp/captcha.jpg", "temp/sprite.jpg", 'template')
    
    if positions:
        logger.info(f"识别到 {len(positions)} 个图案位置")
        
        for i, (x, y) in enumerate(positions):
            logger.info(f"图案 {i + 1} 位于 ({int(x)}, {int(y)})")
            slideBg = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="slideBg"]')))
            style = slideBg.get_attribute("style")
            
            import re
            bg_width = float(re.search(r'width:\s*([\d.]+)px', style).group(1))
            bg_height = float(re.search(r'height:\s*([\d.]+)px', style).group(1))
            
            import cv2
            captcha = cv2.imread("temp/captcha.jpg")
            raw_w, raw_h = captcha.shape[1], captcha.shape[0]
            
            final_x = int(x / raw_w * bg_width - bg_width / 2)
            final_y = int(y / raw_h * bg_height - bg_height / 2)
            
            from selenium.webdriver import ActionChains
            ActionChains(driver).move_to_element_with_offset(slideBg, final_x, final_y).click().perform()
        
        confirm = wait.until(EC.element_to_be_clickable((By.XPATH, '//*[@id="tcStatus"]/div[2]/div[2]/div/div')))
        logger.info("提交验证码")
        confirm.click()
        time.sleep(5)
        result = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="tcOperation"]')))
        if result.get_attribute("class") == 'tc-opera pointer show-success':
            logger.info("验证码通过")
            return
        else:
            logger.error("验证码未通过，正在重试")
    else:
        logger.error("验证码识别失败，正在重试")
    
    reload = driver.find_element(By.XPATH, '//*[@id="reload"]')
    time.sleep(5)
    reload.click()
    time.sleep(5)
    process_captcha(driver, wait)

def download_captcha_img(driver, wait):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.wait import WebDriverWait
    
    if os.path.exists("temp"):
        for filename in os.listdir("temp"):
            file_path = os.path.join("temp", filename)
            if os.path.isfile(file_path) or os.path.islink(file_path):
                os.remove(file_path)
    
    try:
        current_ua = driver.execute_script("return navigator.userAgent;")
    except Exception:
        current_ua = None
    
    slideBg = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="slideBg"]')))
    img1_style = slideBg.get_attribute("style")
    img1_url = get_url_from_style(img1_style)
    logger.info("开始下载验证码图片(1): " + img1_url)
    download_image(img1_url, "captcha.jpg", user_agent=current_ua)
    
    sprite = wait.until(EC.visibility_of_element_located((By.XPATH, '//*[@id="instruction"]/div/img')))
    img2_url = sprite.get_attribute("src")
    logger.info("开始下载验证码图片(2): " + img2_url)
    download_image(img2_url, "sprite.jpg", user_agent=current_ua)

def download_image(url, filename, user_agent=None):
    import requests
    
    os.makedirs("temp", exist_ok=True)
    
    headers = {}
    if user_agent:
        headers['User-Agent'] = user_agent
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 200:
            path = os.path.join("temp", filename)
            with open(path, "wb") as f:
                f.write(response.content)
            return True
        else:
            logger.error(f"下载图片失败！状态码: {response.status_code}")
            return False
    except Exception as e:
        logger.error(f"下载图片异常: {e}")
        return False

def get_url_from_style(style):
    import re
    return re.search(r'url\(["\']?(.*?)["\']?\)', style).group(1)

def safe_get(driver, url, timeout=60):
    modules = import_selenium_modules()
    TimeoutException = modules['TimeoutException']

    try:
        driver.get(url)
    except TimeoutException:
        logger.warning(f"页面加载超时({timeout}s)，停止剩余加载并继续: {url}")
        try:
            driver.execute_script("window.stop();")
        except Exception:
            pass

def run_checkin(account_user=None, account_pwd=None):
    modules = import_selenium_modules()
    webdriver = modules['webdriver']
    ActionChains = modules['ActionChains']
    By = modules['By']
    EC = modules['EC']
    WebDriverWait = modules['WebDriverWait']
    TimeoutException = modules['TimeoutException']
    
    current_user = account_user or user
    current_pwd = account_pwd or pwd
    driver = None
    retry_stats = {'count': 0}

    masked_user = f"{current_user[:3]}***{current_user[-3:] if len(current_user) > 6 else current_user}"
    
    class PrefixAdapter(logging.LoggerAdapter):
        def process(self, msg, kwargs):
            return '[%s] %s' % (self.extra['prefix'], msg), kwargs

    logger_adapter = PrefixAdapter(logger, {'prefix': masked_user})
    
    try:
        logger_adapter.info(f"开始执行签到任务...")
        
        logger_adapter.info("初始化 Selenium（账号专属配置）")
        driver = init_selenium(current_user)
        
        # 注意：不要注入 stealth.min.js，也不要覆盖 navigator.* 属性。
        # 新版 Cap 人机验证会检查：
        #   - window/document/navigator 上的 cdc_* 等自动化变量（init_selenium 已自动清理）
        #   - navigator 上的 own property（覆盖 webdriver/hardwareConcurrency 等会被直接判定为自动化）
        #   - iframe.contentWindow 是否被 Proxy 替换（替换后验证消息会被丢弃，表现为 instr_timeout）
        # 因此这里不再注入任何指纹/反检测脚本。
        
        wait = WebDriverWait(driver, timeout)
        
        load_cookies(driver, current_user)
        logger_adapter.info("正在跳转积分页...")
        safe_get(driver, "https://app.rainyun.com/account/reward/earn")
        time.sleep(3)
        
        if "/auth/login" in driver.current_url:
            logger_adapter.info("Cookie 已失效，使用账号密码登录")
            
            try:
                username = wait.until(EC.visibility_of_element_located((By.NAME, 'login-field')))
                password = wait.until(EC.visibility_of_element_located((By.NAME, 'login-password')))
                login_button = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR,
                    "form.auth-login-form button[type='submit']")))
                username.send_keys(current_user)
                password.send_keys(current_pwd)
                login_button.click()
            except TimeoutException:
                logger_adapter.error("页面加载超时")
                return {
                    'status': False, 'msg': '页面加载超时', 'points': 0,
                    'username': masked_user,
                    'retries': retry_stats['count']
                }
            
            captcha_state = wait_login_captcha(driver, timeout)
            if captcha_state == "tencent":
                logger_adapter.warning("触发验证码！")
                try:
                    captcha_iframe = wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, "iframe[id^='tcaptcha_iframe']")))
                    driver.switch_to.frame(captcha_iframe)
                    process_captcha(driver, wait)
                finally:
                    driver.switch_to.default_content()
            elif captcha_state == "cap":
                logger_adapter.warning("触发人机验证，正在尝试自动完成...")
                passed, reason = solve_cap_captcha(driver, timeout, logger_adapter)
                if passed:
                    logger_adapter.info("人机验证已通过")
                else:
                    logger_adapter.error(reason)
            else:
                logger_adapter.info("未触发验证码")
            
            time.sleep(5)
            driver.switch_to.default_content()
            dismiss_modal_confirm(driver, timeout)
            
            if "/dashboard" in driver.current_url or "/account" in driver.current_url:
                logger_adapter.info("登录成功！")
                save_cookies(driver, current_user)
                safe_get(driver, "https://app.rainyun.com/account/reward/earn")
                time.sleep(2)
            else:
                logger_adapter.error(f"登录失败，当前页面: {driver.current_url}")
                return {
                    'status': False, 'msg': '登录失败', 'points': 0,
                    'username': masked_user,
                    'retries': retry_stats['count']
                }
        else:
            logger_adapter.info("Cookie 有效，免密登录成功！")
        
        if "/account/reward/earn" not in driver.current_url:
            safe_get(driver, "https://app.rainyun.com/account/reward/earn")

        driver.implicitly_wait(0)
        time.sleep(1)
        dismiss_modal_confirm(driver, timeout)
        dismiss_modal_confirm(driver, timeout)

        checked, msg = handle_daily_checkin(driver, logger_adapter, timeout)
        time.sleep(1)
        current_points = get_account_points(driver)
        logger_adapter.info(f"当前剩余积分: {current_points} | 约为 {current_points / 2000:.2f} 元")

        if not checked:
            logger_adapter.error(f"签到失败: {msg}")
            return {
                'status': False,
                'msg': msg,
                'points': current_points,
                'username': masked_user,
                'retries': retry_stats['count']
            }

        logger_adapter.info(f"签到任务执行成功（{msg}）！")
        return {
            'status': True,
            'msg': msg,
            'points': current_points,
            'username': masked_user,
            'retries': retry_stats['count']
        }
            
    except Exception as e:
        logger_adapter.error(f"签到任务执行失败: {e}")
        import traceback
        logger_adapter.error(f"详细错误信息: {traceback.format_exc()}")
        return {
            'status': False,
            'msg': f'执行异常: {str(e)[:50]}...',
            'points': 0,
            'username': masked_user,
            'retries': retry_stats['count']
        }
    finally:
        if driver is not None:
            try:
                logger_adapter.info("正在关闭 WebDriver...")
                try:
                    driver.quit()
                    logger_adapter.info("WebDriver 已安全关闭")
                except Exception as e:
                    logger_adapter.error(f"关闭 WebDriver 时出错: {e}")
                
                time.sleep(1)
                
                try:
                    if hasattr(driver, 'service') and driver.service.process:
                        process = driver.service.process
                        pid = process.pid
                        
                        if os.name == 'posix' and pid:
                            try:
                                subprocess.run(['pkill', '-9', '-P', str(pid)], stderr=subprocess.DEVNULL)
                            except Exception:
                                pass

                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
                            logger_adapter.info(f"已终止 ChromeDriver 进程 (PID: {pid})")
                except Exception as e:
                    logger_adapter.debug(f"清理 ChromeDriver 进程时出错: {e}")
                        
            except Exception as e:
                logger_adapter.error(f"WebDriver 清理过程出现异常: {e}")
        
        try:
            unload_selenium_modules()
        except:
            pass

def parse_accounts():
    usernames_raw = os.getenv("RAINYUN_USER", "").replace("\r\n", "\n").replace("\r", "\n")
    passwords_raw = os.getenv("RAINYUN_PASS", "").replace("\r\n", "\n").replace("\r", "\n")
    
    usernames = [u for u in usernames_raw.split("\n") if u.strip()]
    passwords = [p for p in passwords_raw.split("\n") if p.strip()]
    
    if len(usernames) != len(passwords):
        logger.warning("用户名和密码数量不匹配，只使用匹配的部分")
        min_len = min(len(usernames), len(passwords))
        usernames = usernames[:min_len]
        passwords = passwords[:min_len]
    
    accounts = [(u.strip(), p.strip()) for u, p in zip(usernames, passwords) if u.strip() and p.strip()]
    
    if not accounts:
        single_user = os.getenv("RAINYUN_USER", "username")
        single_pwd = os.getenv("RAINYUN_PASS", "password")
        accounts = [(single_user, single_pwd)]
    
    logger.info(f"检测到 {len(accounts)} 个账号")
    for i, (username, _) in enumerate(accounts, 1):
        masked_user = f"{username[:3]}***{username[-3:] if len(username) > 6 else username}"
        logger.info(f"账号 {i}: {masked_user}")
    
    return accounts

def run_all_accounts():
    import concurrent.futures

    max_retries = int(os.getenv("CHECKIN_MAX_RETRIES", "2"))
    max_workers = int(os.getenv("MAX_WORKERS", "3"))
    stagger_delay = int(os.getenv("MAX_DELAY", "15"))
    
    accounts = parse_accounts()
    results = {}
    
    for i, (username, password) in enumerate(accounts):
        results[username] = {
            'password': password,
            'result': None,
            'retry_count': 0,
            'index': i + 1
        }
    
    pending_accounts = list(accounts)
    current_attempt = 0
    
    while pending_accounts and current_attempt <= max_retries:
        if current_attempt == 0:
            logger.info(f"========== 开始执行签到任务（共 {len(pending_accounts)} 个账号，并发数: {max_workers}） ==========")
        else:
            logger.info(f"========== 第 {current_attempt} 次重试（共 {len(pending_accounts)} 个失败账号） ==========")
        
        failed_accounts = []
        future_to_account = {}
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            for i, (username, password) in enumerate(pending_accounts):
                if i > 0 and stagger_delay > 0:
                     lower_bound = 5
                     upper_bound = max(5, stagger_delay)
                     actual_delay = random.randint(lower_bound, upper_bound)
                     logger.info(f"随机等待 {actual_delay} 秒后启动下一个账号任务...")
                     time.sleep(actual_delay)
                
                account_idx = results[username]['index']
                retry_info = f"（第 {results[username]['retry_count'] + 1} 次尝试）" if results[username]['retry_count'] > 0 else ""
                logger.info(f"========== 启动账号 {account_idx}/{len(accounts)} {retry_info} ==========")
                
                future = executor.submit(run_checkin, username, password)
                future_to_account[future] = username

            for future in concurrent.futures.as_completed(future_to_account):
                username = future_to_account[future]
                account_idx = results[username]['index']
                
                try:
                    result = future.result()
                    results[username]['result'] = result
                    
                    if result['status']:
                        logger.info(f"✅ 账号 {account_idx} 签到成功")
                    else:
                        logger.error(f"❌ 账号 {account_idx} 签到失败: {result['msg']}")
                        results[username]['retry_count'] += 1
                        if results[username]['retry_count'] <= max_retries:
                            failed_accounts.append((username, results[username]['password']))
                except Exception as e:
                    logger.error(f"❌ 账号 {account_idx} 执行异常: {e}")
                    results[username]['retry_count'] += 1
                    if results[username]['retry_count'] <= max_retries:
                        failed_accounts.append((username, results[username]['password']))

        pending_accounts = failed_accounts
        current_attempt += 1
        
        if pending_accounts:
            retry_wait = 60
            logger.info(f"等待 {retry_wait} 秒后开始重试 {len(pending_accounts)} 个失败账号...")
            time.sleep(retry_wait)
    
    final_results = [results[username]['result'] for username, _ in accounts]
    success_count = len([r for r in final_results if r and r['status']])
    
    retry_accounts = [(username, results[username]['retry_count']) for username, _ in accounts if results[username]['retry_count'] > 0]
    if retry_accounts:
        logger.info(f"重试统计: {len(retry_accounts)} 个账号进行了重试")
        for username, count in retry_accounts:
            masked_user = f"{username[:3]}***{username[-3:] if len(username) > 6 else username}"
            final_status = "成功" if results[username]['result'] and results[username]['result']['status'] else "失败"
            logger.info(f"  - {masked_user}: 重试 {count} 次, 最终{final_status}")
    
    failed_count = len(accounts) - success_count
    notify_only_failure = os.getenv("NOTIFY_ONLY_FAILURE", "false").lower() == "true"
    
    if accounts:
        if notify_only_failure and failed_count == 0:
            logger.info("所有账号签到成功，跳过推送通知（NOTIFY_ONLY_FAILURE=true）")
        else:
            try:
                import notify
                logger.info("正在发送通知...")
                
                notification_title = f"雨云签到: {success_count}/{len(accounts)} 成功"
                notification_content = f"雨云自动签到结果汇总：\n\n总账户数: {len(accounts)}\n成功账户数: {success_count}\n失败账户数: {failed_count}\n\n详细结果：\n"
                
                for i, result in enumerate(final_results, 1):
                    if result:
                        if result['status']:
                            notification_content += f"\n{i}. {result['username']}: ✅ 成功 - 积分 {result['points']}"
                        else:
                            notification_content += f"\n{i}. {result['username']}: ❌ 失败 - {result['msg']}"
                
                notify.send(notification_title, notification_content)
            except Exception as e:
                logger.warning(f"发送通知失败: {e}")
    
    logger.info("任务完成，执行最终清理...")
    cleanup_zombie_processes()
    
    all_succeeded = bool(accounts) and failed_count == 0
    if not accounts:
        logger.error("❌ 未解析到任何账号")
    elif all_succeeded:
        logger.info(f"✅ 全部 {len(accounts)} 个账号签到成功")
    else:
        logger.error(f"❌ 存在签到失败的账号: {failed_count}/{len(accounts)} 个未成功")
    
    return all_succeeded


if __name__ == "__main__":
    timeout = int(os.getenv("TIMEOUT", "15000")) // 1000
    max_delay = int(os.getenv("MAX_DELAY", "5"))
    debug = os.getenv("DEBUG", "false").lower() == "true"
    
    user = os.getenv("RAINYUN_USER", "username").split("|")[0]
    pwd = os.getenv("RAINYUN_PASS", "password").split("|")[0]
    
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
    logger = logging.getLogger(__name__)

    ver = "2.9 (有头 Chrome + Xvfb，通过新版 Cap 人机验证)"
    logger.info("------------------------------------------------------------------")
    logger.info(f"雨云自动签到工作流 v{ver}")
    logger.info("------------------------------------------------------------------")
    
    setup_sigchld_handler()
    cleanup_zombie_processes()
    
    if run_all_accounts():
        sys.exit(0)
    
    logger.error("签到未全部成功，以失败状态退出")
    sys.exit(1)
