"""阿里云录音文件识别（FileTrans）RPC POP 客户端（R-032 真实接入）。

采用官方推荐方式：aliyun-python-sdk-core 的 CommonRequest 泛化调用
（SubmitTask / GetTaskResult，见阿里云《Python Demo》帮助文档）。
待识别文件要求公网 URL：视频先上传 OSS（services/aliyun_oss.py）拿到
预签名 URL 再提交，识别完成后删除 OSS 临时对象。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from aliyunsdkcore.client import AcsClient
from aliyunsdkcore.request import CommonRequest

from ..config import get_settings
from .aliyun_oss import AliyunOss
from .asr_progress import SubmissionRejected, accepted_task, clear_progress
from .media_tools import extract_audio_to_wav, needs_audio_extraction
from .transcription import TranscriptResult, TranscriptionError

PRODUCT = "nls-filetrans"
API_VERSION = "2018-08-17"
DEFAULT_REGION = "cn-shanghai"
_RUNNING = {"RUNNING", "QUEUEING"}
_DONE_OK = {"SUCCESS"}
_DONE_EMPTY = {"SUCCESS_WITH_NO_VALID_FRAGMENT"}
POLL_MIN_INTERVAL = 5  # 服务端建议查询间隔适当延长，勿过短


class AliyunFileTrans:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    def _call(
        self,
        action: str,
        method: str,
        body_params: dict | None = None,
        query_params: dict | None = None,
    ) -> dict:
        """单次 RPC 调用（RPC 风格 POP，SDK 自动签名）。"""
        settings = self.settings
        ak = (settings.aliyun_asr_access_key_id or "").strip()
        sk = (settings.aliyun_asr_access_key_secret or "").strip()
        app_key = (settings.aliyun_asr_app_key or "").strip()
        if not (ak and sk and app_key):
            raise SubmissionRejected(
                "未配置阿里云 ASR（需 ECHO_ALIYUN_ASR_ACCESS_KEY_ID/SECRET/APP_KEY）"
            )
        region = (settings.aliyun_asr_region or DEFAULT_REGION).strip()
        client = AcsClient(ak, sk, region, auto_retry=action != "SubmitTask")
        request = CommonRequest()
        request.set_domain(f"filetrans.{region}.aliyuncs.com")
        request.set_version(API_VERSION)
        request.set_product(PRODUCT)
        request.set_action_name(action)
        request.set_method(method)
        for key, value in (body_params or {}).items():
            request.add_body_params(key, value)
        for key, value in (query_params or {}).items():
            request.add_query_param(key, value)
        try:
            raw = client.do_action_with_exception(request)
        except Exception as exc:  # ClientException / ServerException / 网络错误
            raise TranscriptionError(f"阿里云 FileTrans 调用失败: {exc}") from exc
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            raise TranscriptionError(f"阿里云 FileTrans 返回无法解析: {raw!r}") from None
        status = str(data.get("StatusText") or "")
        if status and status not in (_RUNNING | _DONE_OK | _DONE_EMPTY):
            if action == "SubmitTask":
                raise SubmissionRejected(f"阿里云 FileTrans 提交失败: {status}")
            if status.startswith("FAIL"):
                clear_progress()
            raise TranscriptionError(f"阿里云 FileTrans 任务异常: {status}（{data}）")
        return data

    def submit_task(self, file_url: str) -> str:
        body = json.dumps(
            {
                "appkey": (self.settings.aliyun_asr_app_key or "").strip(),
                "file_link": file_url,
                "version": "4.0",
                "enable_words": False,
                "enable_sample_rate_adaptive": True,  # 高采样率自动降采样到 16k
            },
            ensure_ascii=False,
        )
        data = self._call("SubmitTask", "POST", body_params={"Task": body})
        task_id = data.get("TaskId") or data.get("task_id")
        if not task_id:
            raise TranscriptionError(f"提交转写任务失败: {data}")
        return task_id

    def get_result(self, task_id: str) -> dict:
        return self._call("GetTaskResult", "GET", query_params={"TaskId": task_id})

    def transcribe_file(self, video_path: Path | str) -> str:
        return self.transcribe_detailed(video_path).text

    def transcribe_detailed(self, video_path: Path | str) -> TranscriptResult:
        """R-265：额外返回 `Result.Sentences` 的分句时间轴（毫秒）。

        只把音频传上云：视频先用 ffmpeg 抽成 16k 单声道 wav（几 MB），
        识别完成后删除 OSS 临时对象与本地临时 wav。
        """
        path = Path(video_path)
        if not path.is_file():
            raise TranscriptionError(f"视频不存在: {path}")
        extracted: Path | None = None
        upload_path = path
        if needs_audio_extraction(path):
            extracted = extract_audio_to_wav(path)
            upload_path = extracted
        oss = AliyunOss(settings=self.settings)

        key = ""

        def submit() -> str:
            nonlocal key
            try:
                key = oss.upload_file(upload_path)
                url = oss.sign_url(key)
            except Exception as exc:
                raise SubmissionRejected("音频准备失败，尚未提交转写") from exc
            return self.submit_task(url)

        try:
            task_id = accepted_task(submit)
            payload = self._poll_payload(task_id)
            sentences = self._extract_sentences(payload)
            return TranscriptResult(
                text=self._extract_text(payload),
                sentences=sentences,
                source="aliyun",
                precision="sentence" if sentences else "none",
            )
        finally:
            if key:
                oss.delete_object(key)
            if extracted is not None:
                extracted.unlink(missing_ok=True)

    def _poll(self, task_id: str) -> str:
        return self._extract_text(self._poll_payload(task_id))

    def _poll_payload(self, task_id: str) -> dict:
        settings = self.settings
        interval = max(POLL_MIN_INTERVAL, int(getattr(settings, "asr_poll_interval", 0) or POLL_MIN_INTERVAL))
        timeout = max(60, int(getattr(settings, "asr_poll_timeout", 0) or 3600))
        deadline = time.time() + timeout
        while True:
            data = self.get_result(task_id)
            status = str(data.get("StatusText") or "")
            if status in _DONE_OK:
                if not self._extract_text(data):
                    clear_progress()
                    raise TranscriptionError("识别成功但结果为空")
                return data
            if status in _DONE_EMPTY:
                clear_progress()
                raise TranscriptionError("识别结果为空（SUCCESS_WITH_NO_VALID_FRAGMENT）")
            if status not in _RUNNING:
                clear_progress()
                raise TranscriptionError(f"转写任务异常: {status}（{data}）")
            if time.time() >= deadline:
                raise TranscriptionError(
                    "阿里云转写等待超时，结果待核对，稍后可继续查询原任务"
                )
            time.sleep(interval)

    @staticmethod
    def _extract_sentences(result: dict) -> list[dict]:
        """Result.Sentences → [{start_ms,end_ms,text}]；缺时间戳/文本的项跳过。"""
        sentences: list[dict] = []
        for item in ((result.get("Result") or {}).get("Sentences")) or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("Text") or "").strip()
            begin = item.get("BeginTime")
            end = item.get("EndTime")
            if not text or not isinstance(begin, (int, float)) or not isinstance(end, (int, float)):
                continue
            if end <= begin:
                continue
            sentences.append({"start_ms": int(begin), "end_ms": int(end), "text": text})
        return sentences

    @staticmethod
    def _extract_text(result: dict) -> str:
        sentences = ((result.get("Result") or {}).get("Sentences")) or []
        return "\n".join(s.get("Text", "") for s in sentences if s.get("Text")).strip()
