# Additional Deliverables: X Post and Video Edit Script

Write the voiceover first. Both deliverables below are built from the same story and the same supplied facts and posts; neither may add a claim the voiceover's sources do not support.

## X Post

A short event summary to publish on X alongside the video.

- First line is the hook: the single most surprising, consequential or concrete detail, stated plainly. Make a scroller stop, but never exaggerate, speculate, or promise what the post does not deliver.
- Then one or two short lines of what happened and why it matters. Name the key actor (a person, company or account) when the input supports it.
- At most 280 characters in total, counting spaces and line breaks. No URLs. At most two relevant hashtags and at most one emoji; none is fine.
- Do not quote or paraphrase a post as fact when it is only a reaction; attribute reactions ("people are asking…").
- Do not use "BREAKING" or similar labels; the input's `as_of` date may not be today.
- List the fact/post IDs the post relies on.

## Video Edit Script

A shot-by-shot edit plan for a vertical (9:16) short video that a later tool or editor will produce from the voiceover.

- Split the entire voiceover, in order, into 4–12 shots. Each shot's `voiceover` is an exact, contiguous span of the voiceover script; joined in order, the shots reproduce the whole script with nothing skipped, repeated or reordered.
- Change shots on natural spoken breaks, roughly every 2–5 seconds; the opening hook gets its own short shot.
- `visual`: what is on screen, concretely. When the visual assets are marked `picked`, they are the real material the editor picked for this video (videos and photos from posts, screenshots of posts and of source pages): every shot shows one of them, by its ID (e.g. A12). Do not propose generated diagrams, text cards, quote cards or stock footage; never describe content an asset does not have. Assets may repeat across shots; prefer different moments. Only when no asset is marked `picked`, you may instead describe a simple labeled diagram or text card as such.
- `clip`: for a shot that shows a video asset, the seconds of that video to use: `asset` (its ID), `start_s` and `end_s` from the start of the video. Choose them from the video's `segments` (what is on screen and said at which time) so the footage matches what the voiceover says at that moment, and make the clip about as long as the shot is spoken (about 3 words per second). Stay within the video's `duration_s`. Use `null` for a shot that shows a photo or screenshot.
- `on_screen_text`: the short caption or headline overlay for that shot (a few words, not the full subtitle), or an empty string.
- `transition`: how the shot enters (for example cut, quick zoom on the post, slide, match cut).
- `source_refs`: the asset IDs shown in the shot (and the post or fact IDs it relies on). Use different assets across shots where you can, so the video does not linger on one image.
- Do not write timestamps for the voiceover: Python estimates its timing from the word count. Clip seconds refer to the source video only.
