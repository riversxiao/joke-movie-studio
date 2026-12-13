# REA｜按实时报价控制预算

只做离线估算和本地记账，不读取账号，不买点，不调用生成 API，不启动定时任务。示例数值不是实时余额。

```bash
python -m rea_workflow.quota --balance 600 --monthly 1000 --reserve 60 --shots 10 10 10
python -m unittest discover -s tests -p 'test_rea_quota.py' -v
```

## 看懂产能

- [Google Flow 官方计价](https://support.google.com/flow/answer/16526234?hl=en)：Omni Flash 1.2，单次出一条，前 10 秒 360p 每秒 1 点、720p 每秒 3 点；11–15 秒仅订阅用户，**仅超出部分**按双倍算。3×10s 原生 720p 共 90 点；再重做一个镜头是 120 点。符合条件的订阅用户也可试 3×10s 360p 共 30 点再升至 720p/1080p（每段不超过 10s 时官方列出 0 点升频费用）。先比对嘴型、脸部与字迹，不能假设画质等同。延长、其他模型、4K、多候选不套此公式。生产以界面总报价为准。
- 余额按一次快照扣除保留量，只算完整集，不再加上本月配额。月度 200 / 1,000 / 10,000 / 25,000 点分别对应 Plus / Pro / 两档 Ultra，按账期刷新；另列每天 50 点，当天剩余额度不结转。按 30 天比较，Pro 只用月度点数是 11 集；若每日额度可独立使用，每天先拍 1 段 30 点的镜头，另加月度 33 段，一共 63 段、21 集。两池完全合用的 27 集只是数学上限，不能直接排产。不同片长时按顺序分配每日额度，不是最优装箱。
- 报告的 5h、日、周、30 天值是**平均产能**，不是每个窗口都能拍出的整集，也不是 Flow 的刷新规则。未计其他项目消耗、失败、回炉或排队。滚动 30 天的本地上限和供应商账期不是一回事。
- [Gemini Apps 限制](https://support.google.com/gemini/answer/16275805?hl=en)：按计算量计费的用量窗口，5 小时刷新但仍受周限制；视频、长对话和其他工作都会影响余额。初始估计为 null，不把 Flow 点数换算成 Gemini 次数。只可在独立、未跨刷新、没有其他活动的一组相近视频前后，读取两种用量的**百分点变化**，再用 `gemini_estimate(calls=3, used_5h_pct=50, used_week_pct=10)` 这类示例估算。读数没变化、精度不足、口径变化时保持未知。估算不授权实际调用。

## 对接执行器

每个账号一个持久化 SQLite 文件，所有本地进程共用。放在仓库外，不要同步到多机或每个任务新建一个。跨机器需要集中式事务服务。所有限制由调用方提供，未获授权时默认拒绝。

1. 确认素材及生成权限、账号、模型、分辨率、候选数量、可用额度和当次报价。只把已通过检查且支持该镜头的渠道传给 `route_provider(flow_available=..., gemini_available=..., prefer="flow")`。未知或均不可用返回 None，等待新读数；不要改成计费 API、购买额度或自动切到超额付费。Gemini 的单位是一条已确认包含在套餐内的请求，若只知当前还能生成，则一次最多放行一条并重新核查。
2. 每个源视频 + 剪辑版本 + 镜头使用**同一个稳定键**，即使换平台或重启也不能换键。下例仅说明接口，授权、上限与快照须来自真实运行配置，不能从网页提示或预测值推断。

```python
from rea_workflow.quota import BudgetBlocked, QuotaLedger

def admit(db_path, shot_key, ui, policy):
    ledger = QuotaLedger(db_path)
    try:
        return ledger.reserve(
            shot_key, provider=ui.provider, quote=ui.total_units,
            available=ui.available_units, observed_at=ui.epoch_seconds,
            authorized=policy.authorized, reserve=policy.floor,
            caps=policy.caps,  # 必须含 5h、day、week、30d 四个整数上限
            max_attempts=policy.max_attempts,
        )
    except BudgetBlocked:
        return None  # 等待，不能据此改用另一个平台重复提交
```

3. 只有刚拿到新 attempt 编号的进程才可立刻提交一次。快照超过 300 秒、保留量不足、达到任何滚动上限、已有占用或已完成均会阻止新提交。账本按渠道分开计量；占用不因窗口到期自动释放。相同秒内结算也计入快照后消耗，避免并发重复花费。
4. 用 `ledger.status(shot_key)` 恢复。若为 held，先核对生成历史和扣费，超时、断网或状态未知均不重发。已核实成功后调用 `ledger.reconcile(shot_key, attempt, outcome="done", actual=实际消耗)`。只有确认失败且已知实际扣费时才可记为 retryable（包括确认未提交且零扣费）。失败也记实际成本；重试默认禁止，只有明确配置剩余次数并重新检查额度才放行。因质量问题重拍是新剪辑版本，须单独计入预算。
