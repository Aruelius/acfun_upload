# -*- coding: utf-8 -*-

import json
import os
import re
import time
from hashlib import sha1
from math import ceil
from urllib.parse import urljoin

import requests


class AcFun(object):
    def __init__(self):
        self.session = requests.session()
        self.LOGIN_URL    = "https://id.app.acfun.cn/rest/web/login/signin"
        self.TOKEN_URL    = "https://member.acfun.cn/video/api/getKSCloudToken"
        self.FRAGMENT_URL = "https://mediacloud.kuaishou.com/api/upload/fragment"
        self.COMPLETE_URL = "https://mediacloud.kuaishou.com/api/upload/complete"
        self.FINISH_URL   = "https://member.acfun.cn/video/api/uploadFinish"
        self.C_VIDEO_URL  = "https://member.acfun.cn/video/api/createVideo"
        self.C_DOUGA_URL  = "https://member.acfun.cn/video/api/createDouga"
        self.QINIU_URL    = "https://member.acfun.cn/common/api/getQiniuToken"
        self.COVER_RESULT_URL = "https://member.acfun.cn/common/api/getUrlAfterUpload"

    @staticmethod
    def log(*msg: object):
        print(f'[{time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}]', *msg)

    def calc_sha1(self, data: bytes) -> str:
        sha1_obj = sha1()
        sha1_obj.update(data)
        return sha1_obj.hexdigest()

    def login(self, username: str, password: str):
        r = self.session.post(
            url = self.LOGIN_URL,
            data = {
                'username': username,
                'password': password,
                'key': '',
                'captcha': ''
            }
        )
        if r.json()['result'] == 0:
            self.log('登陆成功')
        else:
            self.log("账号密码错误")
            os._exit(0)

    def get_token(self, filename: str, filesize: int) -> tuple:
        r = self.session.post(
            url=self.TOKEN_URL,
            data={
                "fileName": filename,
                "size": filesize,
                "template": "1"
            }
        )
        response = r.json()
        return response["taskId"], response["token"], response["uploadConfig"]["partSize"]

    def upload_chunk(self, block: bytes, fragment_id: int, upload_token: str):
        for _ in range(3):
            r = requests.post(
                url=self.FRAGMENT_URL,
                params={
                    "fragment_id": fragment_id,
                    "upload_token": upload_token
                },
                data=block
            )
            if r.json()["result"] == 1:
                self.log(f"分块{fragment_id+1}上传成功")
                return
            else:
                self.log(f"分块{fragment_id+1}上传失败，重试第{_+1}次", r.text)

    def complete(self, fragment_count: int, upload_token: str):
        r = requests.post(
            url=self.COMPLETE_URL,
            params={
                "fragment_count": fragment_count,
                "upload_token": upload_token
            }
        )
        if r.json()["result"] != 1:
            raise RuntimeError("视频分块合并失败")

    def _post_creator(self, url, **payload):
        operation = url.rsplit("/", 1)[-1]
        r = self.session.post(
            url=url,
            headers={
                "Accept": "application/json",
                "Origin": "https://member.acfun.cn",
                "Referer": "https://member.acfun.cn/upload-video",
            },
            timeout=15,
            **payload,
        )
        content_type = r.headers.get("Content-Type", "未知")
        status = f"HTTP {r.status_code}，Content-Type {content_type}"
        if not r.ok:
            raise RuntimeError(f"AcFun {operation} 请求失败（{status}）")
        try:
            response = r.json()
        except ValueError:
            raise RuntimeError(f"AcFun {operation} 返回了非 JSON 响应（{status}）") from None
        if not isinstance(response, dict):
            raise RuntimeError(f"AcFun {operation} 响应格式错误（{status}）")
        result = response.get("result")
        if response.get("isError") or result != 0:
            reason = f"result={result}" if result is not None else status
            raise RuntimeError(f"AcFun {operation} 请求未成功（{reason}）")
        return response

    def upload_finish(self, taskId: int):
        self._post_creator(self.FINISH_URL, data={"taskId": taskId})

    def create_video(self, video_key: int, filename: str) -> int:
        response = self._post_creator(
            self.C_VIDEO_URL,
            data={
                "videoKey": video_key,
                "fileName": filename,
                "vodType": "ksCloud",
            },
        )
        video_id = response.get("videoId")
        if not video_id:
            raise RuntimeError("AcFun createVideo 响应缺少视频 ID")
        self.upload_finish(video_key)
        return video_id

    def create_douga(
        self,
        file_path: str, # 视频文件路径，建议绝对路径
        title: str, # 稿件标题
        channel_id: int, # 频道ID，查看：https://gist.github.com/Aruelius/69b60a141d38ce1e1bfcfe1104b98d62
        cover: str, # 视频封面图片路径，建议绝对路径
        desc: str = "", # 稿件简介
        tags: list = [], # 稿件标签
        creation_type: int = 1, # 1,转载 3,原创
        originalLinkUrl: str = "", # 转载来源
        *,
        task_id=None,
        ):
        """传入已完成分块合并的 task_id，从创建视频记录继续投稿。"""

        file_name = os.path.basename(file_path)
        if task_id is None:
            file_size = os.path.getsize(file_path)
            task_id, token, part_size = self.get_token(file_name, file_size)
            fragment_count = ceil(file_size / part_size)
            self.log(f"{file_name} 开始上传, 一共{fragment_count}个分块")
            with open(file_path, "rb") as f:
                for fragment_id in range(fragment_count):
                    chunk_data = f.read(part_size)
                    if not chunk_data:
                        break
                    self.upload_chunk(chunk_data, fragment_id, token)
            self.complete(fragment_count, token)

        video_id = self.create_video(task_id, file_name)
        self.submit_douga(video_id, title, channel_id, cover, desc, tags,
                          creation_type, originalLinkUrl)

    def submit_douga(
        self,
        video_id,
        title: str,
        channel_id: int,
        cover: str,
        desc: str = "",
        tags: list = [],
        creation_type: int = 1,
        originalLinkUrl: str = "",
    ):
        """上传封面并用已创建的视频 ID 提交稿件。"""
        data = {
            "title": title,
            "description": desc,
            "tagNames": json.dumps(tags),
            "creationType": creation_type,
            "channelId": channel_id,
            "coverUrl": self.cover(cover),
            "videoInfos": json.dumps([{"videoId": video_id, "title": title}]),
            "isJoinUpCollege": "0",
        }
        if creation_type == 1:
            data["originalLinkUrl"] = originalLinkUrl
            data["originalDeclare"] = "0"
        else:
            data["originalDeclare"] = "1"
        response = self._post_creator(self.C_DOUGA_URL, data=data)
        douga_id = response.get("dougaId")
        if not douga_id:
            raise RuntimeError("AcFun createDouga 响应缺少稿件 ID，请先检查稿件管理")
        self.log(f"视频投稿成功！AC号：{douga_id}")

    def cover(self, image_path: str):
        """上传封面并返回 AcFun 分配的地址，需登录。"""
        config = self._post_creator(
            self.QINIU_URL,
            json={"fileName": os.path.basename(image_path)},
        )
        info = config.get("info")
        if not isinstance(info, dict):
            raise RuntimeError("AcFun 封面上传响应缺少凭证信息")
        token = info.get("token")
        endpoints = info.get("httpEndpointList")
        if not token or not isinstance(endpoints, list) or not endpoints:
            raise RuntimeError("AcFun 封面上传响应缺少凭证或上传地址")
        endpoint = endpoints[0]
        if not isinstance(endpoint, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", endpoint):
            raise RuntimeError("AcFun 返回了无效的封面上传地址")

        upload_url = f"https://{endpoint}/api/upload"
        part_size = 1024 * 1024
        with open(image_path, "rb") as image:
            image_size = os.fstat(image.fileno()).st_size
            if not image_size:
                raise RuntimeError("封面文件为空")
            for part, offset in enumerate(range(0, image_size, part_size)):
                size = min(part_size, image_size - offset)
                block = image.read(size)
                if len(block) != size:
                    raise RuntimeError("封面文件在上传时发生变化")
                self._post_cover_upload(
                    f"{upload_url}/fragment",
                    params={"upload_token": token, "fragment_id": part},
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Range": f"bytes {offset}-{offset + size - 1}/{image_size}",
                    },
                    data=block,
                )
        self._post_cover_upload(
            f"{upload_url}/complete",
            params={"upload_token": token, "fragment_count": ceil(image_size / part_size)},
        )

        response = self._post_creator(
            self.COVER_RESULT_URL,
            json={"token": token, "bizFlag": "web-douga-cover"},
        )
        cover_url = response.get("url")
        if not isinstance(cover_url, str) or not cover_url.strip():
            raise RuntimeError("AcFun 响应缺少封面地址")
        self._verify_cover_url(cover_url)
        return cover_url

    def _post_cover_upload(self, url: str, *, params, headers=None, data=None):
        operation = "封面分块上传" if url.endswith("/fragment") else "封面分块合并"
        # 上传网关可能对 requests 的默认标识返回空的 HTTP 200。
        headers = {"User-Agent": "AcFunUpload", **(headers or {})}
        try:
            r = requests.post(
                url=url, params=params, headers=headers, data=data,
                timeout=30, allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError(f"{operation}时网络请求失败") from None
        if not 200 <= r.status_code < 300:
            raise RuntimeError(f"{operation}失败（HTTP {r.status_code}）")
        try:
            receipt = r.json()
        except ValueError:
            raise RuntimeError(f"{operation}未收到有效回执（HTTP {r.status_code}）") from None
        result = receipt.get("result") if isinstance(receipt, dict) else None
        if result not in (1, "1"):
            reason = f"result={result}" if type(result) is int else "结果字段无效"
            raise RuntimeError(f"{operation}未成功（{reason}）")
        if data is not None and "size" in receipt and receipt["size"] != len(data):
            raise RuntimeError("封面分块回执的字节数不匹配")

    def _verify_cover_url(self, cover_url: str):
        url = urljoin(self.COVER_RESULT_URL, cover_url)
        for delay in (0, 1, 2):
            if delay:
                time.sleep(delay)
            try:
                with requests.get(
                    url,
                    headers={"Referer": "https://member.acfun.cn/"},
                    stream=True,
                    timeout=5,
                ) as image:
                    status = image.status_code
                    content_type = image.headers.get("Content-Type", "").lower()
                    if status == 200 and content_type.startswith("image/"):
                        return
                    failure = f"HTTP {status}，Content-Type {content_type or '未知'}"
                    if status != 404 and not 500 <= status < 600:
                        break
            except requests.RequestException:
                failure = "封面地址网络请求失败"
        raise RuntimeError(f"AcFun 封面地址当前不可读取（{failure}），稿件未提交")
