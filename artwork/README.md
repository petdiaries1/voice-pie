# Make artwork (experiment)

Paints thumbnail artwork on GitHub's free runners with Z-Image-Turbo (Apache 2.0),
run by [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp).
It does not change the video or upload workflows.

- Run it: **Actions → Make artwork → Run workflow**, type a description and choose
  how many versions. Or edit `artwork/prompt.txt` and commit it.
- Get the pictures from **Artifacts** at the bottom of the run page.
- Save the one you like as `video_scripts/<script name>.png`. The thumbnail step
  adds the headline.

**To remove it:** delete the `artwork/` folder and `.github/workflows/artwork.yml`.
