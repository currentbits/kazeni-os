# Recent Studio projects

Standalone Studio keeps up to 12 recently opened projects on the owner's computer. Opening a project moves it to the top of the list. When you return to a project, Studio can restore its last local conversation if it is still available.

The recent list stores canonical checkout paths and the last selected conversation ID for each project in the private Kazeni state directory. The default file is `~/.local/state/kazeni/studio-projects.json`. Listing recents only reads this file. Studio uses its usual project opening checks when you choose a checkout. You can remove a project from recents even after moving or deleting its folder. Removing it from the list leaves the checkout and saved conversations intact.
