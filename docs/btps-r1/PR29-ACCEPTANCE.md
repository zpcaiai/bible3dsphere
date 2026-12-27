# BTPS v1.1.0 · PR 29 的原始验收记录

本次后端代码为 `3f9439ffb192799a8ba149cf90f9308e7179d8e4`。起点为 `c6713ba`，已纳入主线
`01a295f` 的迁移回滚修复。**发布仍阻塞**。保留原始测试、失败样本和全部分母。
这里的工程测试均为本地执行。GitHub 对候选提交的检查和独立验收单独判定。

## 原始范围与结果

| 范围 | 已实测 | 尚缺或失败 |
| --- | --- | --- |
| R1-02 | 原资格库 PostgreSQL 17.12 两次独立连接，逐行重算 857 个版本、827 个治理对象（Batch 09 的 527 项和 Batch 10 的 300 项）、30 个旧版、2 个语料库、550 个经文指纹和 3,580 条绑定，摘要匹配 | 两次连接使用同一所有者角色，每页独立只读快照。最小权限回读及外部独立签署仍为 `NOT_RUN` |
| R1-04 | 0254 撤权与恢复、允许名单修订、发布限制、审核详情和会话重查。HTTP 私有缓存与 ASGI 切片 16/16，含该切片的 PG17.5 组合回归 85/85 | 原完整应用用例仍有一处冲突。跨进程名单切换与浏览器缓存需分别验收 |
| R1-09 | macOS PostgreSQL 17.0、pgvector 0.7.4、PostGIS 3.5.0beta1，真实应用启动并应用 243 项迁移。原集成测试 48/49，0 跳过，另有 2/2 撤权后重新审核测试通过。五个进程分片复跑 323/323 个原始来源用例 | 指定 rootless Linux 镜像环境 `NOT_RUN`。替代运行环境保留原失败 |
| R1-11 | 已核对工单与治理内容对应关系、学习者年龄限制、HTTP 缓存响应。Web 使用独立仓库和独立提交 | 新 Web 候选的浏览器证据须绑定两端版本，物理移动设备 `NOT_RUN` |

原始失败为 `backend/tests/test_ai_formation_integration.py` 的
`test_r1_publication_rechecks_current_authority[reviewer]` 第 606 行。
该断言期望恢复管理员权限且释放锁后可立即发布（200）。
GOV-02 要求撤销前的审核不得自动恢复，实测接口拒绝（409）。
缺少的审批必须由有权限的审核员针对当前内容摘要重新提交，之后由独立发布者显式发布。
保留原断言，等待规则负责人裁定。补充测试未计入原来的 49 项。

未将合成账号计入人工资格。原始资产仍为 0/4,135 个人工审核位、
0/827 个已发布治理对象、0/200 个完成盲评位。发布、签署与生产部署均未执行。

## 迁移与回退注意事项

- 保持功能开关关闭。先在一次性副本上检查迁移账本及 0254 的触发器。
  旧审批保留审计历史，缺少审核员身份代次或名单修订号时不能用于重新发布。
- `backend/routers/ai_formation.py` 的 `_REVIEW_AUTHORITY_ENV` 定义七个角色的名单变量。
  每个名单分别配套同名加 `_REVISION` 的变量，使用规范小写、非零 UUID。
  每次变更及恢复名单都应生成新值，同步更新全部工作进程。
  如果复用旧值，进程无法识别其间未观察到的撤销。配置切换未确认时维持停用。
- 0254 的 DOWN 只适用于账本头与目录符合条件且没有审核历史的副本。
  有历史时保留数据和账本，保持停用，采用向前修复。不得清空审核记录来允许回滚。
- HTTP 响应头覆盖 formation 路由已处理的正常和错误响应。
  该结果未覆盖代理缓存清除、路由外异常、跨设备实时通知或在用浏览器的内存状态。

## 复核入口

仅使用独立的本地一次性数据库和合成账号。原生用例依赖隔离的
`NATIVE_AUTH_TEST_DSN`，完整应用用例依赖独立的应用测试数据库、固定启动数据和
七个名单修订变量。不得使用线上库。以下为测试选择命令，运行前需在各自隔离环境配置依赖。

```sh
PYTHONPATH=backend:.:backend/tests/native_scenario python3.11 -m pytest \
  --import-mode=importlib --confcutdir=backend/tests/native_scenario -q \
  backend/tests/native_scenario/test_btps_formation_asgi.py \
  backend/tests/native_scenario/test_btps_formation_no_store.py \
  backend/tests/native_scenario/test_btps_review_epoch_http.py \
  backend/tests/native_scenario/test_btps_paused_learner_age.py \
  backend/tests/native_scenario/test_btps_case_review_status.py
PYTHONPATH=backend:. python3.11 -m pytest -q backend/tests/test_ai_formation_integration.py
```

v1.1.0 来源 ZIP 的 SHA-256 为 `cc2a63610106e008f8b28d41f4ab4fc213de52344e15f307b6c089692aaf46fa`。
经文序列化依据 v1.2.0 来源 ZIP，SHA-256 为
`048a9fc65c2a48a062be95172cd86a96b186fab999d22c4c7c0ae8bf62f06dcc`。
原始数据与账户信息留在受控证据目录。
