from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    INVALID_URL = "INVALID_URL"
    METADATA_FAILED = "METADATA_FAILED"
    NO_MATCH = "NO_MATCH"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    CONVERSION_FAILED = "CONVERSION_FAILED"
    ORIGINAL_UNSUPPORTED = "ORIGINAL_UNSUPPORTED"
    NATIVE_UNAVAILABLE = "NATIVE_UNAVAILABLE"
    QUEUE_FULL = "QUEUE_FULL"
    RATE_LIMITED = "RATE_LIMITED"
    CANCELLED = "CANCELLED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INVALID_REQUEST = "INVALID_REQUEST"
    ACCESS_DENIED = "ACCESS_DENIED"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"


PUBLIC_ERROR_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.INVALID_URL: "请输入有效的音乐单曲链接。",
    ErrorCode.METADATA_FAILED: "暂时无法读取这首歌的信息，请稍后重试。",
    ErrorCode.NO_MATCH: "没有找到能够确认是同一版本的完整音源。",
    ErrorCode.SOURCE_UNAVAILABLE: "音源服务暂时不可用，请稍后重试。",
    ErrorCode.CONVERSION_FAILED: "音频转换失败，请换一个音源后重试。",
    ErrorCode.ORIGINAL_UNSUPPORTED: "暂不支持直接保存这种音轨，请在高级选项中改用 MP3。",
    ErrorCode.NATIVE_UNAVAILABLE: "没有找到同一录音的原生 320 kbps MP3 或无损文件，未降级或转码。可在高级选项中更换输出格式。",
    ErrorCode.QUEUE_FULL: "当前任务较多，请稍后再试。",
    ErrorCode.RATE_LIMITED: "提交太频繁，请稍后再试。",
    ErrorCode.CANCELLED: "任务已取消。",
    ErrorCode.INTERNAL_ERROR: "处理时发生内部错误，请稍后重试。",
    ErrorCode.INVALID_REQUEST: "请求内容格式不正确。",
    ErrorCode.ACCESS_DENIED: "没有权限访问这个任务。",
    ErrorCode.JOB_NOT_FOUND: "没有找到这个任务。",
}


def public_error_message(code: ErrorCode) -> str:
    return PUBLIC_ERROR_MESSAGES[code]


def classify_error_message(message: str, *, stage: str | None = None) -> tuple[ErrorCode, bool]:
    normalized = message.casefold()
    if any(word in normalized for word in ("取消", "cancelled", "canceled")):
        return ErrorCode.CANCELLED, False
    if any(word in normalized for word in ("请输入", "链接格式", "http(s)", "无效字符")):
        return ErrorCode.INVALID_URL, False
    if any(word in normalized for word in ("没有找到能", "无法确认", "严格匹配", "严格校验", "候选")):
        return ErrorCode.NO_MATCH, False
    if any(
        word in normalized
        for word in (
            "ffmpeg",
            "转码",
            "转换",
            "音频轨道",
            "音频文件",
            "mp3 文件",
            "写入 mp3",
            "时长不匹配",
            "试听片段",
        )
    ):
        return ErrorCode.CONVERSION_FAILED, False
    if any(
        word in normalized
        for word in (
            "timeout",
            "timed out",
            "超时",
            "连接",
            "network",
            "http 5",
            "暂时不可用",
            "remote",
            "搜索失败",
            "下载失败",
            "无法读取音源规格",
        )
    ):
        return ErrorCode.SOURCE_UNAVAILABLE, True
    if stage == "metadata" or any(
        word in normalized
        for word in (
            "歌曲信息",
            "歌曲身份信息",
            "metadata",
            "元数据",
            "匿名访问令牌",
            "没有返回歌曲标题",
            "无法从 spotify",
        )
    ):
        retryable = any(word in normalized for word in ("无法获取", "没有返回", "暂时", "超时", "连接"))
        return ErrorCode.METADATA_FAILED, retryable
    return ErrorCode.INTERNAL_ERROR, False


def error_payload(code: ErrorCode, *, message: str | None = None, retryable: bool = False) -> dict:
    return {
        "ok": False,
        "error": message or public_error_message(code),
        "code": code.value,
        "retryable": retryable,
    }
