# BTPS 审核名单换版

本目录由资格库操作员维护。应用在审核、发布和读取时检查数据库中的有效修订号与本进程配置是否一致。名单成员来自受控配置。数据库只保存修订链和变更单引用，无法识别未换号的名单编辑。每次修改名单、撤销或恢复授权都要换号。

## 首次安装

先核对目标主机、数据库、操作员和备份，保持功能关闭。以下命令从仓库根目录运行。连接使用操作员预先配置的 libpq 服务和私有凭据文件。不要把密码或连接串放进命令行、变更单或日志。安装前确认 PostgreSQL 17 已应用迁移 0254，且目标是本次获准的隔离库。应用进程不执行此脚本。

```sh
psql -X -w --single-transaction -v ON_ERROR_STOP=1 \
  -f backend/scripts/btps_review_policy/install.sql
```

安装仅执行一次，初始没有任何启用的审核角色。为独立、非所有者的运行账号配置下列权限。用 `psql -X -w --single-transaction -v ON_ERROR_STOP=1 -v runtime_role="${RUNTIME_ROLE:?}" -f -` 读取这段 SQL，先确认该角色没有继承管理权限。

```sql
GRANT USAGE ON SCHEMA btps_authority TO :"runtime_role";
GRANT EXECUTE ON FUNCTION btps_authority.current_revisions() TO :"runtime_role";
GRANT SELECT (reviewer_role, revision, previous_revision, enabled)
    ON btps_authority.reviewer_history TO :"runtime_role";
```

这仅列出新增的策略读取权限。运行账号还需原有应用业务授权。它不得拥有策略对象、创建对象、改写历史或管理触发器。验证实际连接池的身份与权限，禁止把安装账号用作应用账号。

## 核对当前链头

以下只读查询列出所有已有角色的最新修订，包括被停用的角色。仅当该角色从未登记时，才用字面值 `INITIAL` 作为前序。先核对变更单批准的前序，不要自动读取一个新前序后重试旧请求。

```sql
SELECT h.reviewer_role, h.revision, h.enabled, h.change_reference, h.recorded_at
FROM btps_authority.reviewer_history AS h
WHERE NOT EXISTS (
    SELECT FROM btps_authority.reviewer_history AS n
    WHERE n.reviewer_role = h.reviewer_role AND n.previous_revision = h.revision
)
ORDER BY h.reviewer_role;
```

## 一次只换一个角色

使用新的非交互式 `psql` 进程，在默认自动提交和 `READ COMMITTED` 下执行。不要在已有会话或外层事务中调用 `rotate.psql`，也不要加 `--single-transaction`。从已核准的变更单独立获取预期库名、登录角色和前序修订。库名和账号不能独自区分同名集群。

```sh
psql -X -w -qAt -v ON_ERROR_STOP=1 \
  -v expected_database="${EXPECTED_DATABASE:?}" \
  -v expected_operator="${EXPECTED_OPERATOR:?}" \
  -v reviewer_role="${REVIEWER_ROLE:?}" \
  -v expected_revision="${EXPECTED_REVISION:?}" \
  -v operation="${OPERATION:?}" \
  -v change_reference="${CHANGE_REFERENCE:?}" \
  -f backend/scripts/btps_review_policy/rotate.psql
```

- `operation` 只接受 `enable` 和 `disable`。已启用的角色再次 `enable` 会换号。停用和恢复也分别生成全新的 UUID。前序 UUID 必须使用回执中的小写标准格式。
- `change_reference` 使用 1 至 128 个字符的非敏感变更单号，以英文字母或数字开头，后续可含英文字母、数字、点、下划线、斜线和连字符。不要填写审核员信息。
- 成功时进程退出码为 0，标准输出有一行 JSON。记录库名、登录角色、事务号、角色、前序、修订号、启用状态、变更单和时间。回执证明该次写入已提交。另开连接复核上面的链头及 `SELECT * FROM btps_authority.current_revisions();`。后者仅返回启用的链头。变更后如有更新，以实际链头为准。
- 停用后先确认所有实例均拒绝旧批准。恢复时以停用修订号为前序执行 `enable`。把新回执的 `revision` 写入对应名单变量名追加 `_REVISION` 后的配置项，连同新名单分发给所有进程。不同角色不得共用修订号。

| reviewer_role | 名单变量 |
| --- | --- |
| theology_reviewer | AI_FORMATION_THEOLOGY_REVIEWERS |
| pastoral_reviewer | AI_FORMATION_PASTORAL_REVIEWERS |
| child_safety_reviewer | AI_FORMATION_CHILD_SAFETY_REVIEWERS |
| rights_reviewer | AI_FORMATION_PRIVACY_RIGHTS_REVIEWERS |
| content_reviewer | AI_FORMATION_CONTENT_REVIEWERS |
| accessibility_reviewer | AI_FORMATION_ACCESSIBILITY_REVIEWERS |
| release_reviewer | AI_FORMATION_RELEASE_AUTHORITIES |

对照 `backend/routers/ai_formation.py` 的 `_REVIEW_AUTHORITY_ENV`。管理员身份撤销另由 0254 处理。审核员须针对当前内容摘要重新审核，缺失角色补齐后仍须由 `AI_FORMATION_PUBLISHERS` 中的独立授权人显式发布。此操作不能批准内容、自动恢复旧票、发布资格资产或批准上线。

## 异常与恢复

- `55P03` 表示审核、发布、读取或换版占用相关锁。等待事务收尾，核实链头和变更单后再决定。不要中断其他任务。
- `23514` 可能表示前序过期、角色或变更单不合规。核对历史，禁止复用旧 UUID 或改写历史。`42501` 表示权限不足，核实执行身份。
- 断连、非零退出、回执缺失、目标不符或检查失败时保持停用。写入可能已提交而回读未完成。先用独立连接按变更单、角色和前序对账，不要自动重试。确认旧的学习会话、审核页和发布入口都不能使用失效授权。
- 未使用且没有策略历史的安装可在确认后用与安装相同的单事务参数执行 `uninstall_unused.sql`。已有历史时保留策略表和迁移账本，向前换版修复。禁止为回滚删除历史。
