# BTPS v1.1.0 · PR 29 原始验收

**发布门禁为 BLOCK。两个 PR 均保留草稿状态，未合并，未部署。** 本轮未对线上库执行迁移、变更授权或发布。

| 代码 | 固定提交 | 本次核对范围 |
| --- | --- | --- |
| [后端 PR 29](https://github.com/zpcaiai/bible3dsphere/pull/29) | `def998cf6b526fd882ac36d4d5c3360cf57032eb` | 从 `c6713ba` 推进，含主线 `01a295f`。在前一版上新增操作脚本、原生测试与手册 |
| 后端浏览器测试版本 | `4e9956eb92f5c07da198fdc6faa180abd048af9b` | 与 `def998c` 相比只少上述三个文件。应用、迁移和原有测试的字节一致 |
| [Web PR 123](https://github.com/zpcaiai/bible3dsphereWeb/pull/123) | `0ce1616659be22f113ea6d44cf096c3fd8468ea4` | 真实 Chrome、审核页和学习页。管理端独立仓库另列 |
| 独立管理端 | `b167b4abe88babdd5f80095e686ea2a127bd78c5` | 未修改。离线安装失败，构建与浏览器联测为 `NOT_RUN` |

## 原始范围与结果

| 范围 | 已实测 | 尚缺或失败 |
| --- | --- | --- |
| R1-02 | 原资格库 PostgreSQL 17.12 两次独立连接，逐行重算 857 个版本、827 个治理对象（Batch 09 的 527 项和 Batch 10 的 300 项）、30 个旧版、2 个语料库、550 个经文指纹和 3,580 条绑定，摘要匹配 | 两次连接使用同一所有者角色，每页独立只读快照。两份导出分别为 34 页和 106 页。最小权限回读及外部独立签署仍为 `NOT_RUN` |
| R1-04 | 经 0254、共享修订登记和正式换版脚本，在本机真实数据库与两个应用进程中分别撤销、恢复管理员身份与名单资格。补充测试 2/2，撤销后两个进程发布均为 409，重授不恢复历史批准 | 原始 49 项中有 1 项要求重授后立即发布。浏览器轮询存在延迟，不承诺所有客户端瞬时清空 |
| R1-09 | macOS PostgreSQL 17.0、pgvector 0.7.4、PostGIS 3.5.0beta1、完整启动及 243 项迁移。原集成测试 48/49，零跳过。另在 17.5 上运行换版组合回归。冻结来源测试 323/323 | 原应用套件为 `FAILED`。另有 10 个原生场景失败。专用 Linux rootless 环境为 `NOT_RUN`，本机守护进程不符合要求，两份固定镜像均缺失 |
| R1-11 | `4e9956e` 配对 `0ce1616`，本地真实 Chrome 与 PG 共完成 9/9。含审核与撤回、旧摘要拒绝、跨标签页失效、儿童年龄限制、键盘操作和触控模拟 | 独立管理端、实体移动设备、移动屏幕阅读器和独立无障碍验收均为 `NOT_RUN` |

## 失败与未运行项

原始失败为 `backend/tests/test_ai_formation_integration.py` 的
`test_r1_publication_rechecks_current_authority[reviewer]` 第 606 行。
该断言期望恢复管理员权限且释放锁后可立即发布（200）。
GOV-02 要求撤销前的审核不得自动恢复，实测接口拒绝（409）。
缺少的审批必须由有权限的审核员针对当前内容摘要重新提交，之后由独立发布者显式发布。
保留原断言，等待规则负责人裁定。补充测试未计入原来的 49 项。

原生场景在 `c6713ba` 和 `4e9956e` 上的同组 231 项有完全相同的 10 个失败。年龄规则 4 项与内容形状 5 项的夹具修改了正文但未同步摘要。版本并存 1 项与当前多版本拒绝规则冲突。接口均返回 409。保留冲突，待规范负责人裁定。针对一致摘要与版本边界另做的 27 项补充检查独立计数。

未将合成账号计入人工资格。原始资产仍为 0/4,135 个人工审核位、
0/827 个已发布治理对象、0/200 个完成盲评位。发布、签署与生产部署均未执行。

## 测试分母和运行边界

- `def998c` 以五个子进程执行冻结来源套件，分别通过 39、100、107、67、10 项，按 JUnit 标识与原清单核对。原命令为 `python3.11 -B -m pytest <原始选择器> -q -p no:cacheprovider --junitxml=<结果文件>`，五次均退出 0。以下命令需另备一次性 PG、固定启动数据和合成账号。
- 原生换版测试 27/27，覆盖七个角色、过期前序、权限拒绝、事务竞争、提交确认及回读。隔离工作树注入的九种 SQL 故障都触发指定测试失败，恢复原脚本后再次通过。两次对照分别使用 `PYTHONHASHSEED=1` 和 `42`。
- 在 `def998c` 执行 PostgreSQL 组合回归 127/127，退出 0。共调用 40 次 `psql`。含换版 27 项及复测的 100 项。`4e9956e` 有 62 个原生场景模块，690/700 通过。验证前序模块未变后仅计入新增的 27 项，跨版本按用例去重得 63 个模块、717/727。该数为合并统计。原始失败未被补充用例抵消。
- `4e9956e` 的认证套件通过 74/74，脚本套件通过 354/354（包含 323 项来源测试）。原生场景、完整应用、脚本和浏览器分别报告。
- 全应用双进程首次尝试在 128 秒超时，计入 0 项。原时限重跑 2/2，退出 0。原完整应用套件在同样的脚本初始化后退出 1，保留上述原始失败。两组均在私有 PG 的所有者身份运行。PG17.5 上独立的非所有者检查与之分列。
- 本机 Web 依赖中 148/529 个必需项与锁文件不一致。本地使用现有依赖执行的 `npm test` 目标集 238/238，另有 6/6 模拟接口测试，均退出 0。浏览器执行使用本地产物。GitHub Web [CI](https://github.com/zpcaiai/bible3dsphereWeb/actions/runs/52093426580) 在 PR 合并候选上完成 `npm ci`、1,677 项单测、另 13 项定向测试与构建，未在该环境执行这 9 项联测。
- 在单独的空目录对两份锁文件实测 `npm ci --offline --ignore-scripts --no-fund --no-audit`，均退出 1，报 `ENOTCACHED`。管理端缺 18/64 个必需依赖，Web 缺 251/529。未切换到生产 API。
- 9 次浏览器实测包括两项 PG 资格流程、四项非所有者与跨标签流程、三项全应用流程。一次撤权观测中学习页在 2,393 毫秒、审核页在 9,863 毫秒后收回内容。触控模拟记录 79 条禁止存储的响应，回放核对 12 帧。自动无障碍检查仍有一项对比度结论待确认。两次隔离 iOS 模拟器尝试因负载终止，实际执行 0 项。不得由 Chrome 模拟推定真机结果。

## 迁移与回退

- 保持功能开关关闭。先在一次性副本核对 0254 迁移账本、身份代次及触发器，按[审核名单操作手册](../../backend/scripts/btps_review_policy/README.md)安装独立登记表、授予受限应用读取权限。应用不会自动创建策略或授予权限。
- 每个角色由独立操作员用 `rotate.psql` 提交换版。只有确认已提交并从另一连接核过链头后，才能将回执中的新 UUID 配入对应的 `_REVISION` 变量。停用及恢复各占一次换版，全部工作进程同步前保持关闭。回执丢失或连接中断先对账。
- 从未写入策略历史的副本才可按操作手册卸载。0254 的 DOWN 还要求账本头与目录符合条件且没有审核历史。有历史时保留数据和账本，停用并向前修复。旧批准不得用于重新发布。
- 生产数据、人员资格和独立签署未纳入这批操作。主线合并会触发数据库迁移和部署，故保留草稿。

## 复核入口

以下为用例选择命令。只在隔离目录中使用临时数据库，`NATIVE_AUTH_TEST_DSN` 指向临时原生测试库，`DATABASE_URL` 与 `TEST_DATABASE_URL` 指向同一个完整应用测试库。换版测试还需可用的 PostgreSQL 17 客户端与创建测试库的权限。完整应用测试另需已准备的同版本扩展、启动资产以及七个角色的名单与修订配置。本次在应用初始化完成、首次写入审核前由测试夹具调用操作手册中的安装和换版命令，不会随下列 pytest 命令自动执行。不要使用在线库。

```sh
PYTHONPATH=backend:.:backend/tests/native_scenario python3.11 -m pytest \
  --import-mode=importlib --confcutdir=backend/tests/native_scenario -q \
  backend/tests/native_scenario/test_btps_policy_rotation.py \
  backend/tests/native_scenario/test_btps_policy_ledger.py \
  backend/tests/native_scenario/test_btps_review_epoch_migration.py \
  backend/tests/native_scenario/test_btps_review_epoch_http.py \
  backend/tests/native_scenario/test_btps_paused_learner_age.py \
  backend/tests/native_scenario/test_btps_case_review_status.py
PYTHONPATH=backend:. python3.11 -m pytest -q backend/tests/test_ai_formation_integration.py
```

v1.1.0 来源 ZIP 的 SHA-256 为 `cc2a63610106e008f8b28d41f4ab4fc213de52344e15f307b6c089692aaf46fa`。
经文序列化依据 v1.2.0 来源 ZIP，SHA-256 为
`048a9fc65c2a48a062be95172cd86a96b186fab999d22c4c7c0ae8bf62f06dcc`。
原始数据与账户信息留在受控证据目录。
