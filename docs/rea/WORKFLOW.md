# REA 短剧工作流：从多账号选题到双语成片

这条工作流和 EP001 付费 API 脚本独立。默认本地离线，不登录浏览器、不扣点、
不发稿。实际 Flow 或 Gemini 生成走已授权的产品界面；没有把网页订阅额度
当成 API 额度，也没有未验证的第三方 UI API。

## 1. 发现与防重

- 将订阅账号存为明确的公开频道 ID 或 handle 白名单。只对这些频道分页，
  使用官方 YouTube Data API 元数据或已核实的本地 feed。
- 初始门槛是 10 万播放且至少达到同频道短视频样本中位数的 2 倍；
  少于 4 条样本时只使用绝对门槛。只凭片长不能确认 Shorts；复核来源与画幅。
- 本地/调度持久状态应以平台 + 视频 ID 去重，完成、已占用、提交不明都排除。
  不要把上一次定时任务未发消息当成未生成。原始快照要写抓取时间和来源；
  发布久的作品和新作品可分池评估，避免拿累计播放量冒充增速。

```bash
# 可选的联网采集：使用自有的 YouTube Data API key，不下载媒体。
python -m rea_workflow.sources @creator_one @creator_two --pages 3 > snapshots.json
# 纯离线：seen.json 是已经完成、已占用或提交不明的视频 ID 数组。
python -m rea_workflow shortlist snapshots.json --seen seen.json > backlog.json
```

## 2. 核对原片与分镜

使用公开页面可见的字幕、合法获准的音频或用户有权提供的媒体。保留实际
证据和时间戳。ASR 不懂就标待核，不改写成确信且不从画面猜台词。
每个镜头记录入出点、说话人、站位、景别、视线、动作、停顿、反应和切点。
对白和场景需要强制区分：同一个房间切反打不是换背景；写清楚应听见画外音
还是看见说话人的口型。复刻需要可追溯授权；授权不明只留选题，不输出复刻
请求。另行批准的原创改编用重新写的对白和角色，不把它标成原片复刻。

```bash
python -m rea_workflow plan docs/rea/examples/metadata.json AAAAAAAAAAA \
  docs/rea/examples/evidence.json docs/rea/examples/control.json > plan.json
python -m rea_workflow.packet plan.json --provider flow > takes.json
```

示例是合成试件，不包含任何实际用户影片、私有素材或可使用的素材哈希。
导入拍摄项目时比对实际参考图哈希，至少包含每个角色独立的参考、
一个同框首帧，以及主场景、衣服和左右位置的描述。每段最多 10 秒，不切断
台词。长句无法完整容纳时回到分镜改时序，不自动吃掉词或漏掉结尾。

## 3. 生成、限额与恢复

- 一个片段对应一条确定的请求。用 `request_sha256` 绑定配置、角色、场景及词；
  同时记录 quote、模型、provider、分辨率、提交回执、媒体链接/哈希、尝试次数。
- 提交之前看实际 Flow 当前余额、模型报价；在持续保存的配额台账中占用预算。
  单次提交后应先拿回执再标记成功或失败。网页/网络掉线不等于没提交。
  未知结果保留预算并查项目，禁止立即重新扣点。只重拍没通过的片段。
- Flow 与 Gemini 的可用量分开。Gemini 录像先在真实界面小样校准，确认无额外
  用量或收费，并实测角色、镜头、说话人和停顿，不用比例猜次数。
- 面向定时任务：观察者先生成 backlog 并更新去重状态；满足授权、额度和
  能力门槛才交给生产者。默认制作上限 2 条或 180 点 / 滚动 7 天、8 条或
  720 点 / 滚动 30 天，余额预留 100 点；并发/失败也纳入配额台账。
  自动任务不会把成片发到公开账号。重复无变化只更新检查时间。

## 4. 剪辑、字幕和交接

先看生成素材，不以提示词代替验收：角色脸/衣服不漂、视线和位置正确、
对白完整且归属对、画面动作与音轨同步、反应和停顿没被剪掉；中文观众一眼能看懂。
复核摘要必须绑定实际媒体和字幕哈希，素材变化要重新审批。由实际音轨对齐
中文字幕和英文原句，不把字幕作为生成模型的绘图要求。调用本地后期：
`python -m rea_workflow.rea_post MANIFEST.json --dry-run` 或 `--render`。
输出为竖屏 MP4、双语字幕和可回查的剪辑收据。先在手机画幅确认字幕安全
区域及音量，再保存至获准的私人素材位置。不得自动发布或扩大权限。

```bash
python -m unittest discover -s tests -v
```

## 动作镜头必须用真实运动参考

源镜头清单中，推拉、物体交互、舞台动作或明显的肢体反应等，只要靠时序
才能成立，分析时就标记 `"motion_required": true`。这类镜头先切同一份
有权处理的原始媒体（核对动作前、动作、反应三个时间点），再从这段实际
RGB 视频生成**时间对齐的深度视频**。旁白或对白可按不同小段独立制作，
不要用说话人立绘硬拖动作，也不能用只有动作描述的生成替代。

Joke Movie Studio 只预检并准备素材；深度推理使用现有
[aigc-mv-pipeline 的 H3 ref2va_depth 路线](https://github.com/riversxiao/aigc-mv-pipeline/blob/main/playbook/PIPELINE.md)。
Flow 的视频素材可作独立对照，不等同于显式 depth 控制。缺原片、深度、
能力或批准时搁置该镜头，不扣点重猜。深度推理后还须人工/视觉复核：
遮挡、轮廓和前后景是否随原片变化，头和手的动作是否真实连贯，有无闪烁。
预检对比 SHA-256、源区间、尺寸、帧数、帧率、时长；这些通过不等于
运动的艺术和空间质量通过。

本地清单格式（时间是完整原片时间轴上的该 take 的入出点）：

```json
{
  "version": 1,
  "video_id": "AAAAAAAAAAA",
  "route": "h3_ref2va_depth",
  "takes": [{
    "take_id": "AAAAAAAAAAA-02",
    "source_start_ms": 14000,
    "source_end_ms": 17000,
    "source_rgb": {"file": "media/action-rgb.mp4", "sha256": "<实际 SHA-256>"},
    "depth": {"file": "media/action-depth.mp4", "sha256": "<实际 SHA-256>"},
    "depth_model": "<实际提取模型和版本>"
  }]
}
```

```bash
python -m rea_workflow.packet plan.json --take-id AAAAAAAAAAA-02 \
  --provider h3_ref2va_depth --motion-manifest motion.json > motion-packet.json
```

将该 packet 和已有角色、空镜交给已授权且验证过的 H3 深度路线；此命令**不**
执行深度模型、不启动 Colab、不花额度。静态/对白 take 可分别用 Flow/Gemini
packet。普通 Flow/Gemini 不可导出已打标的动作 take，避免有深度要求的
镜头走回仅文字路径。预检要求 Python 3.11+ 和本地 ffprobe。
