# Android branding overlay (experimental, not an installer)

This tool generates replacement property files and a boot-animation asset in a
**new** overlay directory. It never writes the source tree or image. It requires
an explicitly staged tree with regular (non-symlink) files at
`system/build.prop`, `vendor/build.prop`, `default.prop`, and
`system/etc/NOTICE.html.gz`. It refuses anything other than an explicit Android
11/API 30 system, duplicate properties, conflicting Android versions, overlong
property values, unsafe animation ZIPs and existing output directories.

Example (replace the placeholder profile first; Pillow and DejaVu Sans needed):

```sh
python3 guest-tools/make_boot_animation.py /tmp/brand-boot.zip --profile guest-tools/brand-profile.example.json
python3 guest-os/branding/stage.py --source /path/to/copied-tree --output /path/to/new-overlay \
  --profile guest-tools/brand-profile.example.json --boot-animation /tmp/brand-boot.zip
```

The output's manifest records changed files and the original notice hash, but
**does not contain or replace the notice**, certify its completeness, configure
a wallpaper or launcher, install the overlay, or claim a successful boot. The
candidate-specific offline installer must preserve ownership, mode, SELinux
xattrs, mount paths, source attribution and all required notices, and verify
actual `getprop` results after boot. Source images and user disks must never be
modified. Do not ship until the complete component licences and trademarks are
reviewed. This scaffold cannot make container-specific Waydroid images bootable.
