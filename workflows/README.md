# ComfyUI workflows

BliphuB sends a client's uploaded image + your prompt to ComfyUI using the
workflow files in this folder:

- `image.json`  - image-to-image design generation (ready to use, Stable Diffusion checkpoint)
- `video.json`  - image-to-video (YOU create this once, see below)

## Placeholders
Inside a workflow file, these exact values are replaced automatically:

| Placeholder | Replaced with |
| --- | --- |
| `{{IMAGE}}` | the client's uploaded image (sent to ComfyUI for you) |
| `{{PROMPT}}` | the prompt you type in the Team Console |
| `{{NEGATIVE}}` | a default "avoid" prompt (blurry, low quality, watermark...) |
| `{{SEED}}` | a random number |
| `{{DENOISE}}` | the "how much to change" slider (0.2 = subtle, 0.9 = very different) |
| `{{CHECKPOINT}}` | your first installed checkpoint (or `COMFY_CHECKPOINT` in .env) |

## Creating `video.json` (once)
1. Open ComfyUI (http://127.0.0.1:8188). Use **Workflow > Browse Templates** and pick an
   image-to-video template that your PC can run (e.g. LTX-Video or Wan, depending on your GPU memory).
   Download any models it asks for and make sure it generates a video once by itself.
2. Open **Settings**, enable **Dev mode** options, then use **Save (API Format)**.
3. Open the saved JSON in Notepad and replace:
   - the filename in the `LoadImage` node with `{{IMAGE}}`
   - the positive prompt text with `{{PROMPT}}`
   - the seed number with `{{SEED}}` (optional)
4. Save it here as `video.json`.
