# Cloudflare artwork (experiment)

Tests how well Cloudflare Workers AI paints in oils. It does not change any other
workflow.

- `jobs.json` lists the painting styles, the subjects and which model paints what.
  Commit a change to it, or use **Actions → Make artwork (Cloudflare) → Run workflow**.
- The pictures appear on the
  [`art-preview` branch](../../tree/art-preview) and under **Artifacts**.
- Needs the secrets `CF_AI_TOKEN` and `R2_ACCOUNT_ID`.
- The free allowance is 10,000 neurons a day. Roughly: klein 4B 104 a picture,
  schnell 96, klein 9B 1,360.

**To remove it:** delete `cloudflare_art/`, `.github/workflows/cloudflare-art.yml`
and the `art-preview` branch.
