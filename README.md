<p align="center">
  <img src=".github/readme/banner.png" width="100%" alt="Blazium CI/CD: a release run's job graph and its list of build jobs">
</p>

<p align="center">
  <a href="https://github.com/blazium-games/ci_cd/actions/workflows/trigger_runner.yml"><b>Start a build</b></a> ·
  <a href="https://github.com/blazium-games/ci_cd/actions">Recent runs</a> ·
  <a href="https://blazium.app/download">Downloads</a> ·
  <a href="https://cdn.blazium.app/release/0.9.83/checksum.txt">Example checksums</a> ·
  <a href="docs/REFERENCE.md">Workflow reference</a>
</p>

This repository is the build and release pipeline for the [Blazium Engine](https://github.com/blazium-games/blazium). One run compiles the editor and the export templates for every platform, signs them, and publishes them to the CDN, GitHub releases, the download page, Hub, the CLI and [Blazium Games](https://blazium.games).

It's all GitHub Actions: the workflows live in [`.github/workflows`](.github/workflows) and the reusable steps in [`.github/actions`](.github/actions). The engine repo has no release workflows of its own. Each build job checks out the engine at a given commit, then copies this repo's `.github` folder over it.

## What one run produces

| Platform | Editors | Export templates |
|---|---|---|
| **Windows** | x86_64, x86_32, arm64, each also with .NET (C#) | release and debug for x86_64, x86_32 and arm64, each also with .NET |
| **macOS** | universal (x86_64 + arm64), also with .NET | universal, also with .NET |
| **Linux** | x86_64, x86_32, arm64, arm32, each also with .NET | release and debug for x86_64, x86_32, arm64 and arm32, each also with .NET |
| **Web** | | threads and no-threads, regular and dlink (GDExtension), release and debug |
| **Android** | the Android editor | release and debug APKs and the Gradle source, also with .NET |
| **iOS** | | the Xcode template, also with .NET |
| **visionOS** | | the Xcode template, only on request (`visionos` in the `build` input) |

A **Mono glue** job runs first and produces the C# bindings and NuGet packages that every .NET build needs.

## How a release flows

```mermaid
flowchart TB
  T["Trigger Build<br/>(manual)"] -->|repository_dispatch| R["runner.yml"]
  R --> S["Static checks"]
  R --> G["Mono glue"]
  G --> B["Builds<br/>Windows · macOS · Linux<br/>Web · Android · iOS"]
  B -->|tar.gz per build| C[("Cerebro +<br/>DO Spaces")]
  C --> D["deploy_all.yml"]
  D --> E["Editor deploy<br/>sign · zip · checksums"]
  D --> P["Template deploy<br/>rename · .tpz · per-file"]
  E --> O["cdn.blazium.app<br/>GitHub release<br/>itch.io"]
  P --> O
  D --> M["Mac App Store"]
  D --> BG["blazium.games"]
```

1. **Trigger.** Someone runs [Trigger Build](.github/workflows/trigger_runner.yml). It sends a `trigger_build` dispatch with what to build and deploy.
2. **Version.** [`runner.yml`](.github/workflows/runner.yml) reads the engine's `version.py` and works out the next version, the channel and the engine line. 0.6.x and 0.7.x build `blazium-dev` (Godot 4.3); 0.8.x and 0.9.x build `blazium_4.8` (Godot 4.8).
3. **Build.** Each platform workflow compiles its matrix. A finished build is packed as a `tar.gz`, uploaded to DigitalOcean Spaces, and registered with **Cerebro**, the build-tracking service. Cerebro remembers what's already been built for a version and commit, so a rerun (or `run_id` reuse) skips work that's already done.
4. **Deploy.** [`deploy_all.yml`](.github/workflows/deploy_all.yml) pulls the builds back from Cerebro and runs the deploys you asked for:
   - **[Editor deploy](.github/workflows/editor_deploy.yml):** signs the Windows editors, zips every editor, writes `editors.json`, and uploads to the CDN, the GitHub release and itch.io.
   - **[Template deploy](.github/workflows/template_deploy.yml):** renames each template to the file name the editor expects, builds the `.tpz` bundles plus per-file downloads, and writes `template_files.json` and `details.json` (the mirror list the editor's template manager reads).
   - **[Walled gardens](.github/workflows/walledgardens_deploy.yml):** the macOS editor as a signed installer for the Mac App Store.
   - **[Blazium Games](.github/workflows/blazium_games_deploy.yml):** uploads the release's editors and templates to the engine's store page. [Hub publication and recovery](https://github.com/blazium-games/blazium-hub/actions/workflows/publish-store.yml) run in the Hub repository, where the signed runtime and sealed symbols can be verified together.

## Trust: signing, notarization, checksums

| What | How |
|---|---|
| Windows editors | Signed with **SSL.com** cloud signing as Divine Games in Editor deploy, before they're zipped. |
| macOS editor | Signed with a Developer ID certificate, notarized by Apple, and stapled, during the macOS build. |
| Mac App Store build | Re-signed with the distribution identity and packaged with `productbuild`. |
| Android | Release APKs are signed with the Blazium keystore. |
| Every file | After the uploads, the version job publishes `checksum.txt` to GitHub and the CDN using GitHub’s SHA-256 digests. Run `sha256sum -c --ignore-missing checksum.txt` alongside the downloaded assets. Older CDN lists use filename-first SHA-512 entries. `editors.json` and `template_files.json` also carry a SHA-256 per file, which `blazium-cli` checks after downloading. |
| Export templates | Not code-signed, on purpose. Exporting rewrites the template's resources and embeds the game data, which would break a signature anyway. Sign your game when you export it (the Windows export preset's `codesign/*` options). |

To check a download on Windows:

```powershell
Get-FileHash .\Blazium_v0.9.83_export_templates.tpz -Algorithm SHA512
Get-AuthenticodeSignature .\BlaziumEditor_v0.9.83_windows.64bit.exe
```

## Running a build

Open **Actions → [Trigger Build](https://github.com/blazium-games/ci_cd/actions/workflows/trigger_runner.yml) → Run workflow**:

| Input | What it does |
|---|---|
| `type` | `nightly`, `prerelease` or `release`. This is the channel and the CDN folder. |
| `production` | Turns on `production=yes` (optimized builds, no debug symbols). Use it for releases. |
| `branch` | The engine branch to build: `blazium_4.8` for 0.9.x or `blazium-dev` for 0.6.x. |
| `build_type` | `templates`, `editors`, or both. |
| `build` | Platforms: `linux, macos, windows, web, android, ios, monoglue`. Use `macos-templates` instead of `macos` to ship the macOS export templates without the macOS editors, for example while Apple refuses notarization. Add `visionos` for the visionOS export template. It is off by default, needs a Vision Pro to test, and has no .NET version. |
| `deploy` | Where to ship: `templates, editors, platforms, web_editor, walledgardens, blazium_games`. Leave it empty to only build. |
| `force` | Rebuild even if Cerebro already has the builds. |
| `run_id` | Reuse the builds of an earlier run and only deploy. |
| `symbol_run_id` | The run that compiled the builds you reuse. Desktop and Android deploys need its sealed symbols. Empty uses `run_id`. |

Every job writes what it did to its run summary: which builds it reused, what it uploaded, and the checksums it wrote.

## When a release is missing on blazium.games

The store upload carries the engine's sealed symbols, so crash reports stay unreadable without it. It waits for the editor and template deploys, and is skipped when one of them fails.

- **Recovery run.** Run Trigger Build again with `run_id` set to the first run, `branch` set to the commit it built and `deploy` set to what failed. If the first run had to skip the store, the recovery makes up for it with the first run's symbols, even when `deploy` does not name `blazium_games`. It never uploads the Hub.
- **Check.** The job **Is the release on blazium.games?** turns a `release` red when the store upload was wanted and did not happen, and warns when nobody asked for it. Its summary has the exact command.
- **By hand.** Once the GitHub release has all its files, start the upload alone. `RUN` is the number of the run that compiled the engine. Its symbols are kept for 14 days.

```bash
gh workflow run blazium_games_deploy.yml -R blazium-games/ci_cd --ref blazium-dev -f deploy_channel=release -f engine_version=VERSION -f symbol_run_id=RUN -f include_editors=true -f include_templates=true -f include_hub=false
```

Starting it twice is safe. A build that is already in the store with its file is skipped, and one that stopped halfway is finished. To replace a faulty build, delete it in the store first.

## What it needs

Secrets are stored at the organization level and passed to every workflow with `secrets: inherit`.

| Purpose | Secrets |
|---|---|
| Storage and CDN | `DO_ACCESS_KEY`, `DO_SECRET_KEY`, `DO_SPACE_NAME`, `DO_SPACE_REGION`, `CDN_URL` |
| Cerebro | `CEREBRO_URL`, `BLAZIUM_AUTH` |
| Windows signing (SSL.com) | `ES_USERNAME`, `ES_PASSWORD`, `ES_TOTP_SECRET`, `CREDENTIAL_ID` |
| Apple signing and notarization | `BUILD_CERTIFICATE_BASE64`, `P12_PASSWORD`, `KEYCHAIN_PASSWORD`, `APPLE_ID`, `APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID`; for the App Store build also `DEPLOY_CERTIFICATE_BASE64`, `INSTALL_CERTIFICATE_BASE64`, `DEPLOY_PROVISION_PROFILE_MAC_BASE64` |
| Android signing | `GODOT_ANDROID_SIGN_KEYSTORE_BAS64`, `GODOT_ANDROID_SIGN_PASSWORD`, `GODOT_ANDROID_KEYSTORE_ALIAS` |
| Releases and stores | `PRIVATE_GITHUB_PAT`; Docker Hub (`DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN`, `DOCKER_ORG_USERNAME`, `DOCKER_ORG_TOKEN`); itch.io (`BUTLER_CREDENTIALS`); blazium.games (`BLAZIUM_ACCESS_TOKEN`, `BLAZIUM_SECRET_KEY`) |
| Browser player | `PLAYER_ENGINE_TOKEN`: a fine-grained token for `games_player` and `games_cli` only, with **Contents** and **Pull requests** (read and write). After a `release` with templates, it opens one pull request in each that adds the version to the browser player. Without it, that step is skipped. |

Everything runs on GitHub-hosted runners: Ubuntu for most jobs and deploys, `windows-latest` for Windows, `macos-15` for macOS and iOS, and `macos-26` for visionOS.

## Repository layout

| Path | What's there |
|---|---|
| [`.github/workflows`](.github/workflows) | The runner, one build workflow per platform, and the deploy workflows. |
| [`.github/actions`](.github/actions) | Reusable steps: Cerebro calls, downloads, renames, zipping, checksums, version handling, artifact name lists. |
| [`.github/scripts`](.github/scripts) | Shell helpers used by the actions, such as the zip builder. |
| [`deploy/macos`](deploy/macos) | Entitlements for the Mac App Store build. |
| [`tools`](tools) | Small Node scripts for loading secrets into GitHub. |
| [`docs/REFERENCE.md`](docs/REFERENCE.md) | Notes on each workflow and action, with their inputs. |

## Related

- [blazium](https://github.com/blazium-games/blazium): the engine this pipeline builds.
- [cerebro](https://github.com/blazium-games/cerebro): the build-tracking service the workflows report to.
- [blazium-hub](https://github.com/blazium-games/blazium-hub) and [blazium-cli](https://github.com/blazium-games/blazium-cli): read the catalogs this pipeline publishes.
- [blazium.app/download](https://blazium.app/download): the download page built on those catalogs.

Found a problem with a build? Report it in [blazium-games/support](https://github.com/blazium-games/support).
