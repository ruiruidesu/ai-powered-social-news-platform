# Storytelling Agent — Baby Step (30s)

这是 AI Power Social News Platform 的 30 秒新闻口播生成模块。目标：把新闻事实与真实网络反应写成自然、吸引人的美式英语短视频口播。

## 运行时加载

1. `system_prompt.md` — 固定的生成任务、流程与输出格式。
2. `style_profile.md` — 稳定复用的叙事风格规范。
3. 每次新的新闻材料 — 主题、事实、来源链接，以及可选的评论与真实素材。

## Baby Step 交付

- 一条适合 **30 秒以内** 配音的英文稿（目标约 85–95 个英语单词）。
- 一句 Story Angle。
- 事实与来源对应表。
- 与口播相匹配的简明画面建议。

## 使用方法

将 `system_prompt.md` 放入 System 指令，将 `style_profile.md` 作为上下文，再提交一条新的新闻输入。用人工审核确定是否采纳脚本，随后进入配音和视频制作。

本阶段只实现 **生成 → 人工确认**。无需引入 Evaluator、自动打分或多轮修订 Agent。
