# Text Summarizer

The Text Summarizer turns verified news material into the drafts for one short news video: a 30–60 second voiceover in American English, an X post, and a shot-by-shot edit script. It is called by the writer worker of Social News Desk, and it can also run on its own through `main.py` (see the main README, section 12).

## Prompts loaded at run time

All prompts are loaded in full from `prompts/`:

1. `system_prompt.md`: the task, the steps and the output format.
2. `style_profile.md`: the narration style, reused for every story.
3. `x_post_and_edit_script.md`: rules for the X post and the edit script.

The news material for each run (topic, facts, source links, picked posts and, in the desk, the picked assets) is added after the prompts.

## Output of one call

One Gemini call returns JSON validated against the Pydantic models in `schemas.py`:

- **Story angle**: one sentence.
- **Voiceover script**: 30–60 seconds (about 90–180 words); the model chooses the length the story needs.
- **Claim and source map**: each claim in the voiceover, linked to the facts, post IDs or URLs it rests on.
- **Visual plan**: 4–6 short suggestions for what to show, each tied to a line of the voiceover.
- **X post**: at most 280 characters, no URLs, with the post and fact IDs it is based on.
- **Edit script**: 4–12 shots whose voiceover spans cover the whole voiceover in order, each with its visual, on-screen text and transition. In the desk, each shot uses one picked asset (`A<id>`) and, for a video, the start and end seconds to show.

Shot times are estimated in Python (3 words per second), not by the model. Markdown for review is rendered from the JSON in code.

## Rules

- Raw post text is never translated or rewritten.
- Output that fails validation is an error, never a partial success.
- The result is a draft: a person confirms it on the web page before any video is made.
