> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 旧家具循环运力匹配

家具再利用站点调度员处理再利用家具的搬运委托和电梯限制。服务产出带家具装车顺序的同路回收清单。
[请求与发布契约](docs/SPEC.md) · [规则和退化场景](docs/DEPTH.md)

## 本地演示

```sh
PYTHONPATH=src python3 -m liftshare.cli demo
python3 -m unittest
```

演示在临时数据库中执行正常决策、业务变更、退化决策与回滚。`diagnostics` 包含来源版本、过滤原因和排序证据。

## HTTP 服务

```sh
docker compose up -d --build --wait
curl http://127.0.0.1:18218/healthz
curl http://127.0.0.1:18218/routes
```

Compose 使用固定时钟的演示档案，端口只绑定本机。演示请求和变更数据位于 `sample_data/salvage_pickups.json`。
决策端点是 `POST /load-plan`。在本地演示中可用 `Authorization: Bearer field-demo-local`。
接入真实数据时直接启动 `python3 -m liftshare.api --db state/decisions.sqlite`，通过环境变量配置运营端与读取端身份，按《请求与发布契约》导入档案。

## 含糊指代确认回执

查询遇到“那边的柜子”这类同时拿不准品类与楼栋的说法时，`POST /load-plan`（带 `session` 与正整数 `turn`）首轮返回 `status: "confirmation-required"` 的确认回执：只问一个可判别的差别，选项仅含当前凭证有权查看的家具，并附每个解读的装车结果与剩余时间；解读会派出不同家具时，答复前不会出具装车单。下一轮提交 `answer`（选项 `option_id` 或维度取值）后才签单；若选中的委托在等待期间已撤回或失效，接口返回 409 `signing-refused`。CLI 可用 `python3 -m liftshare.cli confirm FILE` 与 `answer FILE` 走同一链路，规则与 TRAP-61～64 见 [规则和退化场景](docs/DEPTH.md)。

## 连续操作

`cli seed` 写入初始示例，`cli publish FILE` 发布增量，`cli versions` 查看切换历史。
`cli load-plan FILE` 执行在线决策，`cli inspect FILE` 查看分模块证据，`cli rollback FILE` 恢复历史快照。
`FILE` 支持 `-` 作为标准输入。CLI 命令通过 `PYTHONPATH=src python3 -m liftshare.cli` 调用。
