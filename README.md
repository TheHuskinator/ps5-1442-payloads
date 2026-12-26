# PS5 14.42 Payloads — auto-updating Payload Manager repo

This is a personal custom repository ("source") for **PS5 Payload Manager**. A GitHub Action checks the GitHub releases of the repos listed in [`sources.json`](sources.json) every hour, and republishes the catalog with the newest version, date and SHA-256 checksum of each payload. Your PC does not need to be on.

**Catalog URL for Payload Manager:**

```
https://thehuskinator.github.io/ps5-1442-payloads/payloads.json
```

You can also open the [landing page](https://thehuskinator.github.io/ps5-1442-payloads/) in a browser to see the current versions and checksums.

## Add it in Payload Manager

1. Open the Payload Manager dashboard on the PS5.
2. Go to **Settings** (gear icon) → **Manage Sources**.
3. Click **Add Source**, paste the catalog URL above, and press **Add**.

## Add or remove a repo

1. Open [`sources.json`](sources.json) on GitHub and click the pencil (Edit) button.
2. **To add a repo**, copy an existing block and change:
   - `id`: a short stable name, lowercase letters, digits, `. _ -` only. Don't change it later, because favorites and autoload entries are tied to it.
   - `name`, `category`, `description`: what shows in Payload Manager.
   - `repo`: `owner/name` of the GitHub repo.
   - `include_prereleases`: `true` if the newest builds are marked as pre-releases (ShadowMountPlus and ViceTuner do this).
   - `asset_glob`: which release file to use, e.g. `"kstuff.elf"`, `"ps5upload*.elf"`, or `["shadowmountplus.elf", "*.zip"]`. If the match is a `.zip`, the `.elf` inside it is extracted and hosted here.
   - `zip_elf_glob`: (only for zips) which `.elf` inside the zip to use, e.g. `"shadowmountplus*.elf"`.
   - `filename`: the file name saved on the PS5, ending in `.elf`.
3. **To remove a repo**, delete its block.
4. Click **Commit changes**. The catalog rebuilds automatically within a minute or two. You can also start a rebuild by hand from **Actions → Update payload catalog → Run workflow**.

If one repo fails (for example it is renamed or has no matching file), it is skipped with a warning and the rest of the catalog still publishes.

## How it works

- [`scripts/build_catalog.py`](scripts/build_catalog.py) reads `sources.json`, lists each repo's releases, ignores drafts (and pre-releases unless enabled), and picks the most recently **published** release that has a matching file. Sorting by publish date matters because ShadowMountPlus `1.7beta14a` was published after `1.17beta13b`.
- Plain `.elf` release files are linked straight to GitHub. `.elf` files that come out of a `.zip` are hosted on this site under `payloads/<id>/`.
- [`.github/workflows/update.yml`](.github/workflows/update.yml) runs the script hourly, on every push to `main`, and on demand, then deploys the result to GitHub Pages.

Payload Manager itself is intentionally not listed, because it does not accept self-updates from custom repositories.
