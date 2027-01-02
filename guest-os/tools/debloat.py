"""Which features and apps an Android image must lose, and how to remove them.

The debloat is split into four layers. Layer 1 (the VINTF declarations) stays in
`stage_drm_vendor.py`, because it is part of rewriting that manifest. Layers 2
and 3 live here, so the *system* image and the *vendor* image follow one rule:

  layer 2  feature XMLs from `etc/permissions` advertise camera, telephony,
           sensors, bluetooth, nfc, gps, fingerprint, biometrics, consumerir and
           printing to PackageManager. `pm list features` returning
           `android.hardware.camera` on a machine with no camera is what makes
           Chrome and the Play stack probe a device that cannot answer.
  layer 3  the APKs that implement those features. Each one costs boot time
           (dex2oat, then a process) and none can work without its HAL.
           `ContactsProvider` is kept on purpose: Google account sync needs it,
           and it works with no radio.

Neither layer is "safe" in the abstract: removing an APK that something else
links against breaks that consumer. The lists below are the ones this image can
lose, and the caller records every file that was actually removed, so a boot
that regresses can be traced to a specific removal.
"""
import re

# Directories that hold feature XMLs, in search order. The guest also mounts
# system_ext and product, so both are covered.
PERMISSION_DIRS = (
    '/etc/permissions',
    '/system/etc/permissions',
    '/vendor/etc/permissions',
    '/system_ext/etc/permissions',
    '/product/etc/permissions',
)

# XML file stems whose features this container cannot provide, matched as
# prefixes so `android.hardware.camera.xml` and
# `android.hardware.camera.flash-autofocus.xml` are both caught while
# `android.hardware.audio.xml` is not.
UNWANTED_FEATURE_STEMS = (
    'android.hardware.camera',
    'android.hardware.telephony',
    'android.hardware.sensor',
    'android.hardware.bluetooth',
    'android.hardware.nfc',
    'android.hardware.location.gps',
    'android.hardware.fingerprint',
    'android.hardware.biometrics',
    'android.hardware.consumerir',
    'android.software.print',
    # The lock-screen feature declaration. Removing it is the third leg of the
    # keyguard removal, next to ro.lockscreen.disable.default and
    # lockscreen.disabled: an app that asks PackageManager whether this device
    # has a secure lock screen is told no, so nothing offers to set a PIN,
    # pattern or password in the first place.
    'android.software.secure_lock_screen',
    # Nothing here has a face or a fingerprint, and each of these only invites
    # a Settings screen whose enrolment can never succeed.
    'android.hardware.fingerprint',
    'android.hardware.biometrics.face',
    'android.software.face_unlock',
    'tablet_core_hardware_camera',
)

# APK directories on every partition.
APP_DIRS = (
    '/app',
    '/priv-app',
    '/system/app',
    '/system/priv-app',
    '/vendor/app',
    '/vendor/priv-app',
    '/system_ext/app',
    '/system_ext/priv-app',
    '/product/app',
    '/product/priv-app',
)

# APKs to remove, by stem (`.apk` and any `-split` suffix are ignored). This
# list is user-facing bloatware only: the apps a player would open.
UNWANTED_APPS = (
    # User-facing telephony UI
    'InCallUI', 'Dialer', 'Messaging', 'Stk', 'CarrierDefaultApp', 'SimAppDialog',
    # Camera, gallery and media
    'Camera2', 'Snap', 'Aperture', 'Gallery2', 'Music', 'Eleven', 'AudioFX',
    'Recorder', 'FM2', 'PhotoTable', 'BasicDreams', 'LiveWallpapersPicker',
    # Personal information and miscellaneous
    'Calendar', 'Etar', 'Email', 'ExactCalculator', 'DeskClock', 'Contacts',
    'Bluetooth', 'BluetoothMidiService', 'NfcNci', 'BuiltInPrintService',
    'PrintSpooler', 'PrintRecommendationService', 'EmergencyInfo', 'Tag',
)

# Headless backends that SystemServer or another in-image component binds to,
# and therefore must stay even though nothing here shows a UI.
#
#   Telecom             SystemServer.startOtherServices() starts
#                       TelecomLoaderService, which binds to the
#                       com.android.server.telecom package inside Telecom.apk.
#                       With the APK gone the bind fails while the framework is
#                       still starting, and that path ends in SystemServer's own
#                       FATAL EXCEPTION handler.
#   TeleService         the phone service PhoneInterfaceManager lives in it, and
#                       TelephonyRegistry/PhoneSubInfoController resolve it at
#                       boot. hw.nophone does not remove the service, only its
#                       subscription assumptions.
#   MmsService          MmsServiceBroker binds it during startOtherServices;
#                       with no radio it simply never receives an SMS.
#   BlockedNumberProvider
#                       BlockedNumberContract is resolved by the dialer and by
#                       phone-account code that TelephonyRegistry still runs.
#   CarrierConfig       read during telephony initialisation.
#
# None of these draw a UI, so keeping them does not put a phone app on the
# Launcher.
REQUIRED_BACKENDS = (
    'Telecom', 'TeleService', 'MmsService', 'BlockedNumberProvider', 'CarrierConfig',
)

# Kept on purpose. `ContactsProvider` backs Google account sync and needs no
# radio, so it stays even though the `Contacts` UI beside it goes. The Launcher
# is Home, so it is named here rather than left to chance: a debloat that
# removed it would make every boot measure that could never finish.
KEPT_APPS = ('ContactsProvider', 'Launcher3', 'Trebuchet') + REQUIRED_BACKENDS

# The parts of a `.cfg` profile this image keeps working: nothing here touches
# them, but the keymapper needs the input and display devices the debloat leaves
# alone. Stated as a tuple so a future removal can be checked against it.
KEYMAPPER_NEEDS = ('/dev/input/event*', '/dev/dri/card0')

# Init directories on both images. Two spellings of the same directory appear
# here because an image's root may itself be the guest's /vendor.
INIT_DIRS = ('/etc/init', '/etc/init/hw', '/system/etc/init', '/system/etc/init/hw',
             '/vendor/etc/init', '/vendor/etc/init/hw', '/odm/etc/init')

# A recursion guard: an init or app tree never nests this deep.
MAX_DEPTH = 8


def parse_ls_p(line):
    """Split one `ls -p` record into `(mode_octal, name)`; None if it is not one.

    The format is `/inode/mode/uid/gid/name/[/size/]`, so the fields are fixed:
    index 2 is the mode and index 5 the name. Reading them *positionally* is the
    whole point -- searching for "a field that looks like a mode" can match the
    inode instead (a 4- or 5-digit inode is all octal digits), and that is what
    made an earlier script scan silently return nothing on this image.
    """
    if not line.endswith('/'):
        return None
    fields = line.split('/')
    # fields[0] is empty (the record starts with `/`), so the inode is at 1 and
    # the name at 5.
    if len(fields) < 7:
        return None
    mode, name = fields[2], fields[5]
    if not name or set(mode) - set('01234567'):
        return None
    return mode, name


def kind(debug, path):
    """'absent', 'directory', 'regular' or 'symlink:<target>' for a guest path."""
    try:
        text = debug('stat ' + path)
    except Exception:  # noqa: BLE001 - a missing path is the expected failure
        # The callers' `debug` is a strict wrapper that raises when debugfs
        # reports a missing file; for a probe, missing is an answer.
        return 'absent'
    if 'Inode:' not in text:
        return 'absent'
    match = re.search(r'Type:\s*(\w+)', text)
    found = match.group(1).lower() if match else 'other'
    if found == 'directory':
        return 'directory'
    if found in ('symbolic link', 'symlink', 'link'):
        dest = re.search(r'Fast link dest:\s*"([^"]+)"', text)
        return 'symlink:' + (dest.group(1) if dest else '')
    return 'regular' if found == 'regular' else found


def list_dir(image, directory, debug):
    """Names of the entries directly inside a guest directory.

    Empty for a directory that does not exist, because an image without
    `/product` is normal.
    """
    if kind(debug, directory) != 'directory':
        return []
    try:
        listing = debug('ls -p ' + directory)
    except Exception:  # noqa: BLE001 - treated as an empty directory
        return []
    names = []
    for line in listing.splitlines():
        parsed = parse_ls_p(line)
        if parsed is None:
            continue
        _, name = parsed
        if name in ('.', '..'):
            continue
        names.append(name)
    return names


def unwanted_feature_file(name):
    """True when a permission XML advertises a feature this image cannot serve.

    Matched on the stem so a file that carries several features in its name
    (`android.hardware.camera.flash`) is still caught, and compared lower-case
    because these images are inconsistent about capitalisation.
    """
    stem = name.lower()
    if not stem.endswith('.xml'):
        return False
    return any(stem.startswith(prefix) for prefix in UNWANTED_FEATURE_STEMS)


def unwanted_app_dir(name):
    """True when an entry under an app directory is one of the removed APKs.

    Matched on the stem with any `-split`/`.apk` suffix ignored, and matched
    exactly so `Bluetooth` does not also take `BluetoothMidiService` (listed in
    its own right) and `Contacts` does not take `ContactsProvider`.
    """
    stem = name
    for suffix in ('.apk', '.odex', '.vdex', '.art'):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    stem = stem.split('-split')[0]
    if stem in KEPT_APPS:
        return False
    return stem in UNWANTED_APPS


def inventory_apps(image, debug, app_dirs=APP_DIRS):
    """Report directory entries, not package identities or dependency safety."""
    return {directory: sorted(list_dir(image, directory, debug))
            for directory in app_dirs if kind(debug, directory) == 'directory'}


def find_removals(image, debug, feature_dirs=PERMISSION_DIRS, app_dirs=APP_DIRS):
    """Guest paths of every file layers 2 and 3 should remove.

    Deciding happens before anything is deleted, so the report can be produced
    and reviewed first.
    """
    features = []
    for directory in feature_dirs:
        for name in list_dir(image, directory, debug):
            if unwanted_feature_file(name):
                path = directory.rstrip('/') + '/' + name
                if path not in features:
                    features.append(path)
    apps = []
    for directory in app_dirs:
        for name in list_dir(image, directory, debug):
            if unwanted_app_dir(name):
                path = directory.rstrip('/') + '/' + name
                if path not in apps:
                    apps.append(path)
    return features, apps


def remove_tree(image, path, debug, _depth=0):
    """Remove a guest file or directory, deepest entry first.

    debugfs has two verbs and neither does the whole job: `rm` refuses a
    directory ("file is a directory") and `rmdir` refuses a non-empty one, so an
    APK directory has to be emptied and then unlinked. Returns False when the
    path was already gone.
    """
    if _depth > MAX_DEPTH:
        raise ValueError('directory nested too deeply to remove: ' + path)
    found = kind(debug, path)
    if found == 'absent':
        return False
    if found.startswith('symlink') or found != 'directory':
        debug('rm ' + path, True)
        return True
    for child in list_dir(image, path, debug):
        remove_tree(image, path.rstrip('/') + '/' + child, debug, _depth + 1)
    debug('rmdir ' + path, True)
    return True
