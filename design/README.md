# Kazeni design studies

Open [Kazeni.html](Kazeni.html) in a browser. It works offline. Every interaction uses local example data and resets when you reload. The installer cannot access your disks. The assistant and terminal are visual studies.

## Desktop

![Wind desktop with a slim dark bar, a terminal and Kitsu](stills/desktop.png)

The **K** opens a searchable launcher. Press `/` or `Ctrl+K`, start typing, then use the arrow keys and Enter. Press Escape to dismiss. The demo uses these shortcuts inside the Desktop study.

| Key | Workspace |
| --- | --- |
| 1 | Terminal with system details and the current theme palette |
| 2 | Atlas project with the workflow editor, agent status and CI log |
| 3 | Project files, wallpapers and quick settings |
| 4 | Clear desktop with Kitsu |

![Atlas workspace with three tiled windows](stills/tiles.png)

Try **Pause** on the Linux build to see the CI log change. Maximise a window and restore the split. Choose **Tile** to bring back the full project layout. On narrow screens the tiles stack and scroll. The controls below the wallpaper belong to the prototype.

![Orbit theme with the launcher open](stills/launcher.png)

Press `A` for agents, `S` for settings or `K` for Kitsu. Use `T` to reopen the terminal and `F` for project files. All agent activity, window contents and device controls are simulated.

## Mark

![One-colour Kazeni wordmark, symbol and launcher](stills/logo.png)

The [symbol](assets/kazeni.svg) pairs a rising sweep with a shorter trailing stroke. Use one solid colour and keep a quarter of the mark's height clear around it. The launcher uses a rounded square. The wordmark pairs the symbol with Manrope ExtraBold.

## Kitsu

![Copper fox with a cream tail tip and a teal scarf](stills/fox.png)

Choose a pose, then switch to Desktop to see its size in context. The [transparent sheet](assets/fox.png) contains alert, asleep, happy and curious poses in reading order. These are static key poses for future animation. Use workspace 4 to see Kitsu on its own.

## Installer

![Profile selection in the installer with an illustrated progress rail](stills/installer.png)

Walk through the six steps. Selecting Server or Worker skips the desktop theme step. Custom lets you choose shell and agent components. The final review reflects the sample disk, encryption, locale and account choices. No credentials are collected.

## Editing the study

Edit [index.html](index.html) and the [assets](artwork.md). The inline mark uses the paths from the SVG so it works when opened from disk. Run `python3 design/bundle.py` from the repository root to regenerate the portable file. The stills show Wind and Orbit at 1440 × 810. These browser designs inform the [native shell specification](../docs/design.md).
