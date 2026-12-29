# Cloudflare artwork (experiment)

Paints the same description with FLUX.1 schnell and FLUX.2 klein 4B on Cloudflare
Workers AI, so you can compare them. It does not change any other workflow.

- Run it: **Actions → Make artwork (Cloudflare) → Run workflow**, or edit
  `cloudflare_art/prompt.txt` and commit it.
- Get the pictures from **Artifacts** at the bottom of the run page.
- Needs the secrets `CF_AI_TOKEN` and `R2_ACCOUNT_ID`.
- The free allowance is 10,000 neurons a day. One picture from each model uses
  roughly 200.
- Schnell paints a square, so it is trimmed to 16:9. The uncut picture is saved too.

**To remove it:** delete `cloudflare_art/` and `.github/workflows/cloudflare-art.yml`.
