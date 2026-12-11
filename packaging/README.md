# Publishing Bolo

Both channels are free. Nothing here is submitted automatically — each step
below is something you run when you are ready.

## winget (`winget install SSDevStudio.Bolo`)

1. Publish the GitHub release first (with `BoloSetup-<version>.exe`).
2. Generate the manifests from that release (installer URL + GitHub's SHA-256):

   ```powershell
   python packaging\winget\make_manifest.py 1.3.0
   winget validate --manifest packaging\winget\manifests\s\SSDevStudio\Bolo\1.3.0
   ```

3. Optional local test (installs Bolo from the manifest):
   `winget install --manifest packaging\winget\manifests\s\SSDevStudio\Bolo\1.3.0`
4. Submit: fork https://github.com/microsoft/winget-pkgs, copy the
   `manifests\s\SSDevStudio\Bolo\<version>` folder into the same path, and open a
   pull request (or `wingetcreate submit <folder>`). Automated checks run, then a
   moderator merges it — usually within a few days.

For later versions, run `make_manifest.py <new version>` again and submit the new folder.

Note: the installer is not code-signed, so SmartScreen may still warn on first run.
winget accepts unsigned installers.

## Microsoft Store (MSIX)

Individual developer accounts are free when you sign up at
https://storedeveloper.microsoft.com (ID + selfie verification). The Store signs
MSIX packages itself, so no certificate is needed.

1. In Partner Center, reserve the name **Bolo** (or another), then open
   *Product identity* and copy **Package/Identity/Name**, **Publisher** (`CN=…`)
   and **PublisherDisplayName**.
2. Build the app (`build.ps1`), then the package:

   ```powershell
   powershell -ExecutionPolicy Bypass -File packaging\msix\build_msix.ps1 `
       -IdentityName "<Name>" -Publisher "CN=<…>" -PublisherDisplayName "<…>"
   ```

   Output: `dist\Bolo-<version>.msix` (needs the Windows SDK's `makeappx.exe`).
3. Upload it in a new submission. Store notes:
   - It's a full-trust desktop app (`runFullTrust`); say in the certification notes
     that it needs the microphone and global keyboard hooks for push-to-talk dictation.
   - Privacy policy URL is required — the README's privacy section can be linked.

What changes in the Store build (detected at run time, `config.IS_PACKAGED`):

- Updates come from the Store: the GitHub update check and *Check for updates* are hidden.
- *Run on Startup* opens Windows Settings → Apps → Startup (manifest `StartupTask`,
  starts `--minimized` into the tray). The Run registry key is never written.
- `bolo-cli` is available on PATH through an app execution alias.
- Settings, history and meetings live in the package's private copy of
  `%APPDATA%\Bolo` (Windows redirects it), so a Store install and a setup-exe
  install don't share data. Use *Back Up & Restore Settings* to move between them.

### Test the package on this PC before submitting

An unsigned MSIX won't install. Sign a copy with a throw-away certificate whose
subject matches `-Publisher` (run in an elevated PowerShell only if you want to try it):

```powershell
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=SSDevStudio" `
    -CertStoreLocation Cert:\CurrentUser\My -TextExtension @("2.5.29.19={text}")
Export-Certificate -Cert $cert -FilePath bolo-test.cer
Import-Certificate -FilePath bolo-test.cer -CertStoreLocation Cert:\LocalMachine\TrustedPeople
& "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.0.26100.0\x64\signtool.exe" sign /fd SHA256 /sha1 $cert.Thumbprint dist\Bolo-1.3.0.msix
Add-AppxPackage dist\Bolo-1.3.0.msix
```

Remove it afterwards with `Get-AppxPackage *Bolo* | Remove-AppxPackage` and delete
the test certificate from both stores.
