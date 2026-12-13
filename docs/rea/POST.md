# REA 后期：先验片，再剪辑

在仓库根目录运行。**只读或渲染本地文件**，不登录、不调用模型、不上传。Python 3.9+，渲染另需 FFmpeg（libass、libx264、AAC）、ffprobe、fontconfig、Noto Sans CJK SC 和支持硬链接的本地磁盘。不要把下载的素材、人物图、私有链接或凭据提交到 Git。

## 1. 准备剪辑单

以 `episode/edit.json` 为例，先把占位符替换为锁定角色包、场景母版的 64 位小写 SHA-256。角色包可使用固定顺序、含各角色图片哈希的清单文件。素材放在剪辑单所在目录或其子目录。示例是原创对话，不是识别出的真实台词。

```json
{
  "version": 1,
  "episode_id": "rea-001",
  "cast_sha256": "<演员包 SHA-256>",
  "scene_sha256": "<场景母版 SHA-256>",
  "output": "exports/rea-001-v1.mp4",
  "clips": [
    {
      "file": "takes/door-01.mp4",
      "in_ms": 500, "out_ms": 4800,
      "cues": [
        {"start_ms": 200, "end_ms": 1700, "zh": "谁点了咖啡？", "en": "Who ordered coffee?",
         "word_starts_ms": [200, 550, 1090]},
        {"start_ms": 1970, "end_ms": 3500, "zh": "你的闹钟。", "en": "Your alarm clock."}
      ]
    }
  ]
}
```

- 剪辑单按播放顺序排列。每条 `[in_ms, out_ms)` 相对于源视频；字幕和词起点都从**剪完后的本镜头**零点计时。上例第一句对应源片 700 ms。所有时间为整数毫秒。片段和字幕至少 100 ms，不得越界、重叠。最多 60 镜，成品不超过 10 分钟。
- 中英同屏，每句最多 24 个中文字符、54 个英文字符。请在自然停顿处断句，别提前露出包袱。英文可选 `word_starts_ms`：实测词起点逐个对应空格分词，第一个等于字幕起点。有真时间戳才做逐词高亮，否则整句显示，不用均分时间伪造口型同步。
- 笑声、停顿等无台词镜头须显式 `"silent": true, "cues": []`。该字段**不静音**。每段均需带音轨的本地 MP4/MOV；不接受 URL、绝对路径、跨目录、符号链接或外部字幕控制标签。

## 2. 绑定验收，不代替审片

```sh
python -m rea_workflow.rea_post episode/edit.json --hashes
```

只计算指纹，**不会给出通过结论**。对照本次输出，审片者或独立审片代理必须观看相同素材、核对固定角色与站位、场景/道具连续性、台词与双语字幕完整性、口型与反应节奏，无误才把以下字段加入相应 clip：

```json
{
  "media_sha256": "<本镜头 media_sha256>",
  "qa": {
    "status": "pass",
    "media_sha256": "<相同 media_sha256>",
    "cue_sha256": "<本镜头 cue_sha256>",
    "checks": {"identity": true, "scene": true, "dialogue": true, "lip_sync": true}
  }
}
```

`cue_sha256` 绑定整条剪辑决定：集号、镜头序号、累计偏移、角色/场景锁、素材哈希、入出点、无对白标记与本镜头原始字幕。重排、改字或换素材后要复审受影响镜头。它不是数字签名，也不能证明审片人准确判断了口型。保留原始剪辑单和验收依据，不要给未审素材批量填 true。

## 3. 验证并导出

```sh
python -m rea_workflow.rea_post episode/edit.json --dry-run
python -m rea_workflow.rea_post episode/edit.json --render
python -m unittest discover -s tests -p 'test_rea_post.py' -v
```

`--dry-run` 仅读取剪辑单和媒体字节，检查指纹、时间线及 QA，不运行 FFmpeg 或写文件。输出全片时间线仅供检查，不是可再次输入的剪辑单。

`--render` 重新校验素材副本，用 ffprobe 检查音视频轨道、起点与可剪时长。按 30 fps 累计取整画面帧，按 48 kHz 样本剪音轨，等比缩放补边。最终检查两轨时长与计划相差各不超过 40 ms。成功导出同名前缀的竖屏 720×1280 H.264/AAC MP4、中英 ASS、双语 SRT、哈希与时间线回执 `.receipt.json`。任一目标已存在即拒绝覆盖；另起版本。发布前仍需检查成片中的字幕遮挡、笑点与口型。
