# Private native release symbols

Use this action for the Editor, desktop export templates and the runtime used to export a first-party app. It expects the native image and its debug companion in one output directory. For Android it expects the folder with one `libgodot_android.so` for each processor before Gradle strips them. The release gate then opens the APKs, `android_source.zip` and the AAR files in it, and stops when a library has no sealed symbols or still has debug information. The six files of the Android editor are left out by their exact names, because its build keeps no debug information. An empty release, a missing companion, a mismatched identifier or a file with no source lines stops the build.

Linux separates source lines and call frame information across two files. The converter reads the debug companion and the stripped binary together and checks that their build IDs match. A new Linux bundle must include Breakpad STACK CFI INIT records so the stack walker can follow callers. This check runs when creating the bundle. It does not change previously sealed files.

## Release configuration

1. Configure the repository variable `SYMBOL_RECIPIENT_CERT` with the public PEM certificate for the release team. Keep its private key as the `SYMBOL_UNWRAP_KEY` secret restricted to the protected `production` environment. Configure required reviewers and trusted release branches before enabling these workflows. Create and protect the Hub and reporter production environments before their first release. Protect the existing ci_cd and launcher environments as well. Use separate key pairs for ci_cd, Hub, reporter and the games_module → launcher handoff. Only the launcher receives the private key for that handoff. Use a separate release-only RSA key. Never reuse an application signing key.
2. Grant the publisher only the existing project deploy key. Use a trusted release ref and runner. The build job uses the public certificate and has no need for the private key.
3. Run the desktop matrix from a clean build. A prior build cached without sealed symbols cannot be published. Rebuild it. The native converter is pinned to Mozilla dump_syms 2.3.9 with per-platform digest checks.
4. Check the final binaries after signing and packaging. The release gate reads the CodeView identifier and age, GNU build ID or each Mach-O slice UUID independently. Only a matching encrypted payload with function names and line data can pass.
5. Upload through `chauffeur symbols` using the existing registered build UID. The uploader compares the receipt's build UID, row count, debug IDs and SHA-256 checksums with the verified input. Do not print receipts or failed processor output to public logs. If chauffeur fails, only its own error message is shown, without keys, IDs and paths.
6. For manual recovery, select the original build workflow run with matching encrypted artifacts. Missing or stale artifacts require a rebuild. Keep recovery runs and their deployment credentials restricted to authorized maintainers.

## Retention

Keep the private platform copy of official symbols for the life of the supported build. Preserve older versions indefinitely while they can still report. After a build is permanently withdrawn, keep its symbols for at least six years after the last accepted report. The longest current crash history is five years. Do not configure storage lifecycle expiration on platform symbol objects. Never remove a symbol object, build or publishing key while a retained report still depends on it. To rotate keys, re-upload verified identical files under the replacement key before retiring the original. Revoke a compromised key immediately.

The 14-day encrypted CI transfer artifact is temporary. The long-term copy lives in the project's private symbol store. Only official Editor and template matches can resolve frames for other games. Developers receive the resolved frame in their own report. They never receive a download link for the source symbols.

## Local verification

Run `python3 -B .github/actions/official-symbols/test_release.py` on a native runner with its C compiler, OpenSSL 3 and platform debug tools. The test uses an isolated executable, an ephemeral certificate and a mock upload receipt. It never publishes a build.
