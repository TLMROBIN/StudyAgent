# 提问记录 P0 标注与离线评测

冻结版 `sa-gph-1 / explicit-rules-1`。以一条可见学生消息内最多三段可单独核对的表达为单位。每段最多三个内容标签。区间是原消息 Unicode 码点的半开区间。同题和同一学生的改写只能出现在同一个数据划分。

| 字段 | 记录口径 |
| --- | --- |
| 内容 | `locate_fact` 澄清词义或事实，`verify` 核验判断，`compare` 对照至少两个对象，`explain` 追问原因或依据，`interpret_evaluate` 解读或评价，`procedure` 寻找方法，`condition_change` 询问条件变化，`coordination` 协调交流，`unclear` 无法定位。 |
| 具体度 | `explicit` 本句提供可定位对象，`context_resolved` 可由唯一锚点定位，`ambiguous` 仍有多个合理指向。记录锚点来源。短句、公式和长句用同一口径。 |
| 产生机制 | `gap_cued` 明说冲突，`ground_check` 核对共同指代，`action_coordination` 协调操作，`attention_control` 转移讨论焦点。只观察表达信号，其他为 `unknown`。 |
| 求助目标 | `hint_to_continue` 请求有限线索，`check_attempt` 明确给出尝试并请核对，`answer_requested` 要结果或代做，`explain_concept` 请求概念解释，`none` 无请求，`unknown` 无法确定。请求与实际可见帮助分别判，不能按指导阶段代填。 |
| 推理与接手 | 标注学生原话中的判断、依据、步骤、冲突或修订。仅在同题、48 小时与后两次合格轮次范围内且有可核对的提示回指时判断接手。点头、复述、新应用和修订分开。当前规则能识别部分复述与确认，应用和迁移保留未知或未评。 |
| 来源与信心 | 服务端核验的助教按钮、题干、教师模板、原话及混合来源分开。学生输入来源不明是常见结果。逐字段记录 `high / limited / unknown`。学生说出自己的理由属于表达证据，来源与正误需另行判定。 |

用独立合成 JSONL 运行 `PYTHONPATH=. .venv/bin/python -m scripts.evaluate_question_profile path.jsonl`。每行包含 `id`、`subject`、`text`、`expected`（按段的字段金标，可用零基 `segment`）。可选 `visible_reply`、`context`（`Context` 的可信上下文字段，时差用 `elapsed_hours`）、`strata`、`pair_id`、`reviewers`（每字段两个独立标注）、`expected_action`。图题、模板、推荐语、转述、短句、同义短长对及学科分层独立看覆盖、拒判、精确率和过度归因。输出字段精确率及 Wilson 区间、逐标签支持数与 F1、micro/macro F1、标签一致、短长配对和可用的 κ。输出错例 ID 和字段，留待在原合成数据中复查。低于 30 条的分层标证据不足。夹具通过仅是自测。教师标注和对照结果须由独立评审提供。

当前轮对照只产生固定动作码，输入为同一当前轮和经核实的当前任务上下文，工具没有历史输入或持久化。学生答疑不调用该动作选择。教学价值另用相同当前任务、阶段和限长的配对评审，随机交换呈现顺序，分别核对缺口、提示量、归因和泄题，保留独立迁移为后续获准研究。评测命令不运行模型。

规则缩小在可直接核对的请求措辞、可观察触发和有限来源范围，题图 OCR 与引用文本不生成学生依据。未经独立盲测达标维持关闭。
