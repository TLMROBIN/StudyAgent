# 提问记录 P1 本地契约与回滚

此版本增加学生本人提问记录。全校开关和学生保存默认关闭。试点配置明确物理、语文和参与范围后，学生自行开启，后台仅观察符合收集条件的新回合。当前轮答疑、苏格拉底阶段、模型选择、计费与 MinerU 队列沿原路径运行。教师共享和历史提示尚未开放。

## 学生接口

所有请求使用现有登录。响应带 `Cache-Control: no-store`。`ETag` 形如 `"1"`。`If-Match` 接受该值或数字字符串，冲突返回 409，缺少修订返回 428。其他学生的记录 ID 返回 404。

| 方法与路径（省略 `/api/question-profile`） | 契约 |
| --- | --- |
| `GET /me/preferences` | `record_enabled`、`pilot_available`、`available_subjects`、`revision`、`generation`、`notice_version`、`updated_at`。`teacher_share_enabled` 和 `history_enabled` 固定为 false，`share_scope` 为空。 |
| `PUT /me/preferences` | `If-Match: "0"`，请求 `{"record_enabled":true}`，可附 `notice_version:"question-profile-p1"`。返回更新后的偏好和 ETag。关闭请求可在试点停用时提交。 |
| `GET /me?subject=物理` | `status` 为 `disabled`、`no_evidence`、`collecting` 或 `ready`，并返回 `window_days:28`、`distinct_tasks`、`known_tasks`、`observations`、`updated_at`、`coverage_truncated`、`records_may_be_incomplete`。观察有 `action`、`description`、`source_count`、`supporting_tasks`、`after_hint`（适用时 true，否则 null）及最多两个 `evidence_ids`；满足条件才有 `comparison.previous/recent`，分别含 `known_tasks` 和 `supporting_tasks`。 |
| `GET /me/evidence?subject=物理&limit=10` | 返回 `{"items":[...],"next_cursor":null}`。最多每页 30 条。下一页传 `cursor`。分页游标绑定本人与学科，换号或换学科重新加载。 |
| `PATCH /me/evidence/17` | 证据 `If-Match`，请求 `{"action":"correct","reason_code":"wrong_source"}`，或 `{"action":"undo_correction"}`。原因另支持 `wrong_action`、`wrong_context`，也可明确声明 `from_teacher_or_template`、`from_assistant_option`、`wrong_image_or_question` 或 `solved_on_paper`。声明不会升级为已验证来源或迁移。响应返回更新后的证据项及其 ETag。 |
| `DELETE /me/evidence/17` | 传证据修订。成功返回 204。 |
| `DELETE /me/evidence?subject=物理` 或 `?scope=all&generation=2` | 前端先明确展示删除范围，传当前偏好 ETag。全删同时校验偏好返回的 generation。成功返回 204 和新偏好 ETag。 |

证据示例

```json
{
  "id": 17,
  "occurred_at": "2026-12-26T09:30:00+00:00",
  "task_label": "题目关系待确认",
  "actions": ["追问原因或依据"],
  "source_status": "student_typed_source_unknown",
  "uptake_status": "unknown",
  "revision": 1,
  "correction_code": null,
  "can_undo_correction": false,
  "conversation_id": 41,
  "user_message_id": 85
}
```

列表只返回短句、事实状态及站内定位。原对话仍走现有接口鉴权。题目身份仅取明确提供的完整文本题干，做精确归并；没有可靠题键的记录仍可单独查阅。比较只在两个互不重叠的 14 日窗口均有足量样本、来源形式可比且两窗口题目不重复时返回。对同一题行为使用首次纳入的观察，以免重复问法刷新时间。28 天内的有效证据现场重算，纠正或删除立即改变当前读取。时间为 UTC。教师、管理员、旧统计及导出均无个人提问记录读取路径。

## 聊天来源

JSON 增加可选 `"question_input_origin":{"assistant_message_id":84,"option_index":0}`。multipart 使用同名字段，值为 JSON 字符串。索引从 0 开始。客户端明确由建议按钮填入时提交，普通输入省略。服务端检查同一所有者和会话、上一条可见助手消息、位置及文本一致性。失败仅使来源保留未知，正常答疑继续。旧请求省略字段时保留指纹。选项来源只为已核实且可重试的已拒绝请求短时保留在本进程内，使用时再次核对所有者、学科、世代和时间边界。关闭、删除、配置变化或进程重启后按未知处理。SSE 事件沿用原形状。

## 管理及回滚

`GET /api/question-profile/admin/status` 返回运行配置和当前 ETag。管理员在获准窗口可用 `PUT /api/question-profile/admin/config`，传 `If-Match` 和 `{"enabled":false,"subjects":["物理","语文"],"classroom_ids":[],"student_ids":[],"reason_code":"rollback"}`。开启须提供明确班级或学生白名单，另接受 `start_pilot`、`adjust_scope`、`pause_pilot`。该改动使用现有系统配置和审计。状态中的进程指标在本进程已授权试点少于十人时隐藏。

关闭后，读取和提交立即按库内开关拒绝，入队快照在 5 秒内失效，队列仅保留有界消息指针。画像读取或投递错误只计次数，不改变已结算答疑的结束通知。删除和暂停保存仍可用。启用/退订/全删更新个人世代，学科删除更新该学科时间边界。SQLite 清理只针对本功能表中已登记数据，正常证据保留 28 天，已尝试而仍未就绪的作业元数据从首次登记起最多 7 天。到期时清理、重试领取和持租约提交执行相同的截止判断，即使上次清理在截止前也不能发布逾期记录。重新登记按原已完成答复的写入时间拒绝过期指针。单条删除的最小抑制记录随原留存到期。软删由读写入口核对，后台分批清理。默认无数据回扫。

先停用后回滚代码，应用级关闭足以停止采集和显示。新增迁移 `20261226_0033` 前驱 `20261221_0032`。物理回退会删除新增证据、偏好和试点配置，需另获授权。恢复旧备份时应隔离服务，在重新启用前清理新增派生表中的旧数据，以免旧备份恢复已删除记录。新旧后端混跑时保持关闭，并在撤回代码前等待原请求重放 TTL 完成。

记录生成使用进程内 128 条队列、有界规则作业及 SQLite 租约。进程丢失、锁冲突、队列满或尚未刷新授权时可能漏记。首版只在 SQLite 试点，关闭状态适用于其他部署。规则能力与独立教师盲测结果分别报告。

## 本机 AI 求助目标适配器

应用使用原规则采集。现有试点配置和学生开启记录只授权保存提问记录，应用没有 AI 同意、原话来源核验或对外发送范围的凭据，因此后台未注入模型客户端。普通键入的来源依然标为未知。先前授权或拒绝均不因已有记录设置而改变。

本机可用假授权和假客户端注入 `HelpGoalAI`。开启时间之后，只有已完成答疑的新会话首轮纯文字、原规则只识别出一段且求助目标仍未知时，才检查该条原话的额外凭据。凭据须核对本人来源、当时与当前的独立 AI 同意以及可发送范围。AI 输入只含静态说明和该条原话。响应必须为规定的 JSON，给出唯一的明确目标及能逐字核对的完整原话。未知、无效、超时和异常均保留原规则里的未知。

只有第一次租约可以尝试 AI。假客户端排队时只收到一次性取件函数，准备接收时同步调用。取件时从 SQLite 复核租约、原文、出处、保存许可和专项凭据，关闭读会话后直接返回原文。检查与交付在同一调用栈内完成，调用期间 SQLite 写锁可用。写入前再次复核租约、原文和同一凭据。撤回许可、停用或删除期间返回的判断不写入。AI 只补求助目标及其依据区间，沿用现有学生证据展示规则。内容标签、来源、实际获得的帮助和学生行为继续由原规则处理。现有表结构、接口、答疑选模和计次照旧。

画像作业等待假客户端最多两秒，截止后发出取消并继续保存规则结果。迟到结果作废，截止后不能取件。每个采集器最多保留一项尚未结束的调用，期间其他作业走规则，同一记录的后续租约也只走规则。假客户端须采用异步等待，授权复核须短时只读。进程内截止依赖事件循环可运行，同步阻塞会推迟截止处理，忽略取消的调用会占用该槽位直至结束。

真实接通前须有可撤回的独立许可、可核对的本人原话和逐条获准的发送范围，并明确已保存 AI 派生结果在 AI 专项撤回后的处置。其他线程或进程可能在最后一次读库和交付之间提交撤回，本机取件也无法保证与真实传输的首字节原子排序。真实传输需另行验证撤回边界和传输层截止。模型路由可优先读取现有的学科判断首选。当前学科判断流程包括审计上下文、候补或额度联动，共享请求客户端也会更新服务商状态，需先验证单次调用与答疑状态、计次和审计隔离。本机改动不接通该链路。
