# Website

The static website for [kazenios.org](https://kazenios.org): plain HTML and CSS, without scripts, cookies or requests to other hosts. Building it needs only Python 3.11 or later.

```sh
make site         # writes out/site/
make site-check   # builds it and checks the result
```

Look at it on your own computer:

```sh
python3 -m http.server --bind 127.0.0.1 --directory out/site 8000
```

## Before you publish

`make site-check` fails until every value in [config.json](config.json) is decided. While you work on the site, `python3 site/check.py --draft` accepts undecided values and still checks the rest.

| Value | What to enter |
| --- | --- |
| `repository` | The public address of the source code |
| `repository_file` | How that website addresses a file, for example `{repository}/blob/main/{path}` or `{repository}/src/branch/main/{path}` |
| `contact` | A sentence that says how to reach the studio |
| `hosting` | A sentence that names the host and says how long its logs are kept |
| `version` | The release that the site describes |

The check also looks for broken links, requests to other hosts, inline code, missing alt text, wrong picture sizes, heavy pages, and words that must stay out. To check for private names, keep a list outside the repository, with one name per line, and run `python3 site/check.py --private-names FILE`.

## Serve it

[Dockerfile](Dockerfile) builds the site, runs the check and puts the result in a small Caddy server with the settings below. It listens on port 8080, answers health checks at `/healthz`, sends `www.kazenios.org` to `kazenios.org` and keeps no access log. The build stops while a value is undecided. A proxy in front of it has to provide HTTPS:

```sh
docker build -f site/Dockerfile -t kazeni-site .
docker run --rm -p 127.0.0.1:8080:8080 kazeni-site
```

You can also upload the contents of `out/site/` to the root of any static host. The pages use addresses that start with `/`, so they do not work in a subfolder. Set the host to:

- use HTTPS and send HTTP visitors there,
- show `404.html` with status 404 for a missing page,
- compress HTML, CSS and SVG,
- send the headers below.

```text
Content-Security-Policy: default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
Strict-Transport-Security: max-age=31536000
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
Permissions-Policy: camera=(), geolocation=(), microphone=()
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Resource-Policy: same-origin
Cache-Control: public, max-age=3600
```

`Cross-Origin-Resource-Policy` can stop some link previews from showing the picture. If that happens, leave it out for `/assets/social.jpg`.

The `hosting` text in `config.json` describes a direct connection to our server. Correct it before you put Cloudflare or another proxy in between, or when the server keeps its log for another time.

## Change it

| Path | Contents |
| --- | --- |
| `pages/` | One file per page: a title and description, a line with `---`, then the content. `layout.html` goes around it |
| `assets/site.css` | All styles. Light mode shows the Wind landscape at sunset, dark mode shows it in moonlight |
| `assets/img/` | Pictures as `NAME-WIDTH.webp`. The builder finds the widths by itself |
| `root/` | Icons and the manifest |
| `tools/images.py` | Makes the pictures. Only needed when artwork or screenshots change |

In a page, `{{image NAME alt="…" sizes="…"}}` adds a picture, `{{file docs/ci.md}}` links to a file in the repository, and `{{version}}` adds a value from `config.json`. The build stops if a file does not exist.

## Pictures

The screenshots were captured on 24, 27, 30 and 31 December 2026 and are cropped and scaled. Nothing else is changed. The screenshot editor shows a development build of 0.58, the overview shows version 0.57.0, the command menu shows 0.55.1, the other desktop pictures show 0.53.0 and the agent sessions and CI show 0.50.0. The largest size of each picture has the pixels of the original, so that it is sharp on a screen with a high density:

- **Mission Control, the desktop of the virtual machine and the browser pages** come from one session with a real disposable guest. A script played the agent and used the MCP server. It worked on a small sample project made for this purpose. The screen of the virtual machine was set to 2560 × 1600 with a scale of 2, where the default is 1280 × 800, and its terminal to larger letters.
- **Continuous integration** is a real run of the same project on Linux and on a Windows Server 2022 evaluation image.
- **The command menu** comes from the live 0.55.1 desktop boot test at 1280 × 800.
- **Review before sharing** comes from the first 0.58 desktop trial on an encrypted 0.57.0 guest at 1280 × 800. The build report is a test fixture. We covered the sample address and added the arrow in Kazeni.
- **The overview** comes from an encrypted 0.57.0 installation in a virtual machine at 1280 × 800. The workspace named studio was moved ahead of workspace 3 with the keyboard.
- **The desktop, themes, Store, settings, sign-in screen and the page Add your apps** come from one full installation of version 0.53.0 in a virtual machine, at 2560 × 1600 with a scale of 2. The folder Projects was made for the picture.
- **The desktop that blows away** is an illustration made from such a frame. The page counts it apart from the frames of the session.

The landscape, the fox and the mark come from [design/assets](../design/artwork.md). `wind.webp` was enlarged from the 1672 pixels wide original with [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN). `tools/images.py` makes the night version of the landscape from the Wind picture. Do not use the pictures in `design/stills` as screenshots. They show an early prototype.

Look at every new screenshot at full size first. It must not show personal names, addresses, tokens, or artwork from other projects.

The Manrope font is under the [SIL Open Font License](assets/Manrope-OFL.txt).
