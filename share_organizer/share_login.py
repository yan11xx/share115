"""115 扫码登录授权，用于在 Web 页面获取 Cookie。

按 etkn 的实现移植：token / status / login 三步都带设备对应的
User-Agent，Cookie 从登录响应的 Set-Cookie 头中提取。

拿到 Cookie 后，分享枚举可以用登录态访问，从而得到每个文件的
pick_code（提取码）——生成可播放 strm 所必需的字段。
"""
from __future__ import annotations

import base64
import json
import struct
import time
import zlib
from http.cookies import SimpleCookie
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

# 扫码绑定设备。与 etkn 默认值一致。
DEFAULT_APP = "alipaymini"

# 115 各客户端对应的 User-Agent（照抄 etkn 的映射）。
APP_USER_AGENTS = {
    "web": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "ios": "UPhone/1.0.0",
    "115ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 115disk/32.5.0",
    "ipad": "UPad/1.0.0",
    "android": "Mozilla/5.0 115disk/32.5.0 115Browser/32.5.0 115wangpan_android/32.5.0",
    "115android": "Mozilla/5.0 115disk/32.5.0 115Browser/32.5.0 115wangpan_android/32.5.0",
    "qandroid": "Mozilla/5.0 115disk/32.5.0 115Browser/32.5.0 115wangpan_android/32.5.0",
    "qios": "OfficePhone/1.0.0",
    "os_windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) 115Browser/25.0.3.2",
    "os_mac": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) 115Browser/25.0.3.2",
    "os_linux": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) 115Browser/25.0.3.2",
    "apple_tv": "AppleTV11,1/11.1",
    "alipaymini": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 AlipayDefined(nt:WIFI,ws:390|844|3.0) AliApp(AP/10.5.33.8143) AlipayClient/10.5.33.8143 Language/zh-Hans Region/CN",
    "wechatmini": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.42(0x18002a2c) NetType/WIFI Language/zh_CN",
    "harmony": "Mozilla/5.0 (Linux; HarmonyOS) AppleWebKit/537.36 Mobile Safari/537.36 115disk/32.5.0",
}

SUPPORTED_APPS = set(APP_USER_AGENTS)
IOS_APPS = {"ios", "qios", "ipad", "qipad"}

# 扫码客户端列表（与 etkn 的 DEVICE_TYPE 选项一致），供页面下拉选择。
APP_LABELS = {
    "115android": "115 App（安卓）",
    "115ios": "115 App（iOS）",
    "alipaymini": "115 支付宝小程序",
    "wechatmini": "115 微信小程序",
    "web": "115 网页端",
    "android": "115 浏览器（安卓）",
    "ios": "115 客户端（iOS）",
    "ipad": "115 客户端（iPad）",
    "qandroid": "115 管理（安卓）",
    "qios": "115 管理（iOS）",
    "os_windows": "115 浏览器（Windows）",
    "os_mac": "115 浏览器（macOS）",
    "os_linux": "115 浏览器（Linux）",
    "harmony": "115 鸿蒙端",
    "apple_tv": "Apple TV",
}
APP_CHOICES = [{"value": key, "label": label} for key, label in APP_LABELS.items()]

# 二维码轮询状态：0=等待 1=已扫描 2=已登录 -1=过期 -2=取消
STATUS_WAITING = 0
STATUS_SCANNED = 1
STATUS_LOGGED_IN = 2
STATUS_EXPIRED = -1
STATUS_CANCELED = -2


class LoginUnavailable(RuntimeError):
    """扫码登录接口不可用或返回异常。"""


def _user_agent(app: str) -> str:
    return APP_USER_AGENTS.get(app, APP_USER_AGENTS["web"])


def _request_json(
    request: Request, timeout: int = 20, *, opener: Callable[..., Any] | None = None
) -> dict[str, Any]:
    with (opener or urlopen)(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _qr_png_base64(value: str) -> str:
    """把二维码内容转成 PNG base64（不依赖 Pillow）。"""
    import qrcode  # 已随 p115client 安装；纯 Python 生成矩阵

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=4,
    )
    qr.add_data(value)
    qr.make(fit=True)
    matrix = qr.get_matrix()

    scale = 4
    width = len(matrix) * scale
    raw = bytearray()
    for row in matrix:
        line = bytearray()
        for cell in row:
            pixel = 0 if cell else 255
            line.extend(bytes([pixel]) * scale)
        for _ in range(scale):
            raw.append(0)  # PNG filter type 0
            raw.extend(line)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, width, 8, 0, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


class ShareLogin:
    """扫码登录会话管理。一个实例可并发管理多个二维码会话。"""

    def __init__(self, app: str = DEFAULT_APP, request_kwargs: dict[str, Any] | None = None):
        app = (app or DEFAULT_APP).strip()
        self.app = app if app in SUPPORTED_APPS else DEFAULT_APP
        options = dict(request_kwargs or {})
        self.opener = options.pop("opener", None)
        self.request_kwargs = options
        self._sessions: dict[str, dict[str, Any]] = {}

    def _ua(self, app: str) -> str:
        return _user_agent(app)

    def _json(self, request: Request, timeout: int = 20) -> dict[str, Any]:
        return _request_json(request, timeout, opener=self.opener)

    def start(self, app: str | None = None) -> dict[str, Any]:
        """创建一次扫码会话，返回 token 与二维码（PNG base64 + 扫码 URL）。

        app 可覆盖实例默认值，用于页面切换 115 客户端；非法值回退默认客户端。
        """
        requested = (app or self.app).strip()
        app = requested if requested in SUPPORTED_APPS else self.app
        user_agent = self._ua(app)
        url = "https://qrcodeapi.115.com/api/1.0/%s/1.0/token/?app=%s" % (app, app)
        result = self._json(Request(url, headers={"User-Agent": user_agent}))
        if result.get("state") != 1:
            raise LoginUnavailable(
                str(result.get("message") or "115 二维码获取失败")
            )
        data = result.get("data") or {}
        uid = str(data.get("uid") or "")
        qr_value = str(data.get("qrcode") or "")
        if not uid or not qr_value:
            raise LoginUnavailable("115 二维码响应缺少 uid 或二维码内容")

        session_id = str(uuid4())
        self._sessions[session_id] = {
            "uid": uid,
            "time": str(data.get("time") or ""),
            "sign": str(data.get("sign") or ""),
            "app": app,
            "created": time.time(),
            "completing": False,
        }
        try:
            png_b64 = _qr_png_base64(qr_value)
        except Exception:
            png_b64 = ""
        return {
            "session_id": session_id,
            "qrcode_url": qr_value,
            "qrcode_png": png_b64,
            "app": app,
        }

    def status(self, session_id: str) -> dict[str, Any]:
        """轮询扫码状态。etkn: state=0 为过期，data.status=2 为已登录。"""
        session = self._sessions.get(session_id)
        if not session:
            return {"status": STATUS_EXPIRED, "message": "会话不存在或已过期"}
        query = urlencode({
            "uid": session["uid"],
            "time": session["time"],
            "sign": session["sign"],
        })
        url = "https://qrcodeapi.115.com/get/status/?%s" % query
        try:
            result = self._json(
                Request(url, headers={"User-Agent": self._ua(session["app"])}),
                timeout=30,
            )
        except TimeoutError:
            # 115 状态接口是长轮询，没人扫码时会超时；按 etkn 行为当作继续等待
            return {"status": STATUS_WAITING, "message": "等待扫码"}
        except Exception:
            return {"status": STATUS_WAITING, "message": "等待扫码"}
        if result.get("state") == 0:
            return {"status": STATUS_EXPIRED, "message": "二维码已过期，请重新获取"}
        raw_status = (result.get("data") or {}).get("status")
        messages = {
            STATUS_WAITING: "等待扫码",
            STATUS_SCANNED: "已扫码，请在手机上确认",
            STATUS_LOGGED_IN: "登录成功",
            STATUS_EXPIRED: "二维码已过期，请重新获取",
            STATUS_CANCELED: "已取消登录",
        }
        try:
            code = int(raw_status)
        except (TypeError, ValueError):
            code = STATUS_WAITING
        if code not in messages:
            code = STATUS_WAITING
        # 兼容 p115client 的负数状态
        if code == -1:
            code = STATUS_EXPIRED
        elif code == -2:
            code = STATUS_CANCELED
        return {"status": code, "message": messages[code]}

    def fetch_cookie(self, session_id: str) -> dict[str, Any]:
        """登录成功后换取 Cookie 字符串（照抄 etkn 的 Set-Cookie 提取）。"""
        session = self._sessions.get(session_id)
        if not session:
            raise LoginUnavailable("会话不存在或已过期")
        if session.get("completing"):
            raise LoginUnavailable("正在完成授权，请稍候")

        app = session["app"]
        session["completing"] = True
        try:
            login_app = "ios" if app in IOS_APPS else app
            url = "https://qrcodeapi.115.com/app/1.0/%s/1.0/login/qrcode/" % login_app
            request = Request(
                url,
                data=urlencode({"account": session["uid"]}).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": self._ua(app),
                },
            )
            opener = self.opener or urlopen
            with opener(request, timeout=20) as response:
                login = json.loads(response.read().decode("utf-8"))
                cookie_headers = response.headers.get_all("Set-Cookie") or []
            if login.get("state") != 1:
                raise LoginUnavailable(
                    str(login.get("message") or "115 Cookie 登录失败")
                )
            parsed: SimpleCookie = SimpleCookie()
            for header in cookie_headers:
                parsed.load(header)
            cookie = "; ".join(
                "%s=%s" % (key, value.value) for key, value in parsed.items()
            )
            if not cookie:
                raise LoginUnavailable("115 登录响应未返回 Cookie，请重试")
        except Exception:
            session["completing"] = False
            raise
        self._sessions.pop(session_id, None)
        return {"cookie": cookie}

    @staticmethod
    def _extract_cookie(resp: Any) -> str:
        """兼容旧调用：从扫码结果里提取 Cookie 字符串。"""
        if not isinstance(resp, dict):
            return ""
        data = resp.get("data", resp)
        if not isinstance(data, dict):
            return ""
        for key in ("cookie", "cookies", "cookie_str"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                return "; ".join("%s=%s" % (k, v) for k, v in value.items())
        known = {"UID", "CID", "SEID", "KID"}
        if known & set(data.keys()):
            return "; ".join(
                "%s=%s" % (k, v) for k, v in data.items() if v not in (None, "")
            )
        return ""

    def drop(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
