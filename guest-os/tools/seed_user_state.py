"""Pre-provision the settings state a fresh /data would have to migrate.

A blank `/data` makes SettingsProvider run its one-time migration from the
legacy SQLite database to the per-user XML files. Measured on run 47732498555
with the kernel's own view of the framework's main thread, that migration is
where the boot ends:

    NEXUS_MAIN wchan=0 syscall=running state=R
    SettingsProvider$SettingsRegistry.migrateAllLegacySettingsIfNeeded
      -> migrateLegacySettingsForUserLocked
        -> DatabaseHelper.dropDatabase() -> close()
          -> SQLiteConnectionPool.dispose() -> PreparedStatementCache.evictAll()
            -> LruCache.trimToSize() -> java.util.HashMap$Node.getKey

The thread is runnable and spinning in a `HashMap` walk, so it is not a lock and
not a timeout; the Watchdog kills the framework because the handler never
returns.

The migration is skipped when the state files already exist. On Android 11
(`packages/SettingsProvider`, `migrateAllLegacySettingsIfNeeded`) the whole pass
returns as soon as `<user>/settings_global.xml` exists, and the per-user pass
(`migrateLegacySettingsForUserIfNeededLocked`) returns as soon as
`<user>/settings_secure.xml` exists. `AtomicFile.exists()` accepts the base name
or its `.bak`, and the settings themselves are read from the same file, so a
seeded file is honoured as a real state file rather than a marker.

This is the sanctioned exception the mission already allowed: it bakes
initialised user state into `/data` instead of letting the guest compute it on
every fresh disk. It seeds only what the guest cannot get past without --
`Settings.Secure.ANDROID_ID`, which the framework treats as a fatal error to
generate twice -- and it invents no framework behaviour.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import xml.sax.saxutils

DEBUGFS = '/sbin/debugfs'

# From SettingsState: the tag/attribute names and the version at which a value is
# written as its own text rather than base64.
TAG_SETTINGS = 'settings'
TAG_SETTING = 'setting'
ATTR_VERSION = 'version'
ATTR_ID = 'id'
ATTR_NAME = 'name'
ATTR_VALUE = 'value'
ATTR_PACKAGE = 'package'
SETTINGS_VERSION = 121          # SETTINGS_VERSION_NEW_ENCODING

# The framework's own storage layout on this image.
USER_DIR = '/data/system/users/0'
FILES = ('settings_global.xml', 'settings_system.xml', 'settings_secure.xml')


def _android_id():
    """A stable 64-bit id, formatted as SettingsProvider does.

    `ensureSecureSettingAndroidIdSetLocked` generates one only when the value is
    absent, and generating a second one is the error this seed exists to avoid,
    so the value has to be fixed before the first boot rather than derived from
    the wall clock at build time.
    """
    digest = hashlib.sha256(b'nexus-guest-android-id').hexdigest()
    return digest[:16]


def secure_seed():
    """The one secure setting the framework refuses to create twice."""
    return {'android_id': _android_id()}


def render(settings, name=None, *, version=SETTINGS_VERSION, system_defaults=False, ids=None):
    """Render a SettingsProvider state file.

    `settings` maps setting name to value; each entry is attributed to the
    framework package, which is what the platform writes for values it set
    itself.
    """
    lines = ['<?xml version=\'1.0\' encoding=\'utf-8\' standalone=\'yes\' ?>',
             f'<{TAG_SETTINGS} {ATTR_VERSION}="{version}">']
    for setting_name, value in settings.items():
        inner = ''.join([
            f'<{TAG_SETTING} ',
            f'{ATTR_ID}="{xml.sax.saxutils.escape((ids or {}).get(setting_name, _id_for(setting_name)))}" ',
            f'{ATTR_NAME}="{xml.sax.saxutils.escape(setting_name)}" ',
            f'{ATTR_VALUE}="{xml.sax.saxutils.escape(value)}" ',
            f'{ATTR_PACKAGE}="android"',
            (f' defaultValue="{xml.sax.saxutils.escape(value)}" defaultSysSet="true"' if system_defaults else ''),
            ' />',
        ])
        lines.append('    ' + inner)
    lines.append(f'</{TAG_SETTINGS}>')
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _id_for(setting_name):
    """A stable numeric id, as the platform assigns one per setting name."""
    return str(int(hashlib.sha256(setting_name.encode()).hexdigest()[:15], 16) % 10**12)


def seed(image, debug=None, provisioning_diagnostic=False, desktop_seed_diagnostic=False, animation_seed_diagnostic=False, keyguard_seed_diagnostic=False):
    """Write the seed files into an ext4 image and report what was written."""
    image = Path(image)
    if image.is_symlink() or not image.is_file():
        raise ValueError('image must be a regular file, not a symlink')

    def run(command, write=False):
        proc = subprocess.run([DEBUGFS, *(['-w'] if write else []), '-R', command, str(image)],
                              capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
        if write and proc.returncode != 0:
            raise ValueError(f'debugfs failed for {command!r}: ' + (proc.stdout + proc.stderr).strip())
        if any(token in proc.stdout.lower() for token in
               ('filesystem full', 'not enough space', 'allocation failed')):
            raise ValueError(f'debugfs failed for {command!r}: ' + proc.stdout.strip())
        return proc.stdout

    def exists(path):
        return 'Inode:' in run('stat ' + path)

    if keyguard_seed_diagnostic and not animation_seed_diagnostic:
        raise ValueError('keyguard seed requires the fresh animation seed diagnostic')
    if animation_seed_diagnostic and (desktop_seed_diagnostic or provisioning_diagnostic):
        raise ValueError('animation seed cannot be combined with other user-state diagnostics')
    if desktop_seed_diagnostic or animation_seed_diagnostic:
        # Never overwrite user or backup data with a minimal experimental seed.
        protected = [f'{USER_DIR}/{name}' for name in FILES] + [
            f'{USER_DIR}/package-restrictions.xml', f'{USER_DIR}/package-restrictions-backup.xml']
        protected += [f'{USER_DIR}/{name}.bak' for name in FILES]
        if any(exists(path) for path in protected):
            raise ValueError('desktop seed requires fresh data without existing user state')

    # The directory the framework writes into has to exist, be a directory, and
    # carry the ownership Android gives it. A directory debugfs creates is
    # root:root 0755, and SettingsProvider runs as uid 1000: on a real device
    # /data/system is 0775 system:system, /data/system/users is the same, and the
    # per-user directory is 0771 system:system (UserManagerService sets that
    # explicitly). A mis-owned directory in a partition the framework writes to
    # is exactly the kind of thing that turns into an I/O wait rather than an
    # error, so the seed sets them rather than inheriting debugfs defaults.
    ownership = {
        # `set_inode_field mode` writes the whole mode word, so the file-type
        # bits (040000 for a directory) have to be in the value; passing only
        # the permission bits turns the inode into "bad type".
        '/data': (0, 1000, '040771'),
        '/data/system': (1000, 1000, '040775'),
        '/data/system/users': (1000, 1000, '040775'),
        USER_DIR: (1000, 1000, '040771'),
    }
    for directory, (uid, gid, mode) in ownership.items():
        text = run('stat ' + directory)
        if 'Inode:' not in text:
            run('mkdir ' + directory, True)
            text = run('stat ' + directory)
        if 'Type: directory' not in text:
            raise ValueError('not a directory in the image: ' + directory)
        for command in (f'set_inode_field {directory} uid {uid}',
                        f'set_inode_field {directory} gid {gid}',
                        f'set_inode_field {directory} mode {mode}'):
            run(command, True)

    payloads = {
        'settings_secure.xml': render({**secure_seed(), **({'user_setup_complete': '1'} if provisioning_diagnostic else {})}),
        # Global and system hold nothing the guest needs before the framework
        # can write them; their presence is what skips the migration.
        'settings_global.xml': render({'device_provisioned': '1'} if provisioning_diagnostic else {}),
        'settings_system.xml': render({}),
    }
    if animation_seed_diagnostic:
        payloads['settings_global.xml'] = render({
            'window_animation_scale': '0.0', 'transition_animation_scale': '0.0',
            'animator_duration_scale': '0.0'}, system_defaults=True)
    if keyguard_seed_diagnostic:
        payloads['settings_secure.xml'] = render(
            {**secure_seed(), 'lockscreen.disabled': '1', 'user_setup_complete': '1'},
            system_defaults=True, ids={'lockscreen.disabled': '1', 'user_setup_complete': '2'})
        payloads['settings_global.xml'] = render({
            'device_provisioned': '1', 'window_animation_scale': '0.0',
            'transition_animation_scale': '0.0', 'animator_duration_scale': '0.0'},
            system_defaults=True, ids={'device_provisioned': '1'})
    if desktop_seed_diagnostic:
        # Android 11 stores user_setup_complete in secure; global copy is also
        # staged as requested. Preserve android_id. Version 181 is an explicit
        # experiment: the installed provider may upgrade these files at boot.
        options = {'version': 181, 'system_defaults': True}
        payloads['settings_global.xml'] = render({
            'window_animation_scale': '0.0', 'transition_animation_scale': '0.0',
            'animator_duration_scale': '0.0', 'device_provisioned': '1',
            'user_setup_complete': '1'}, **options)
        payloads['settings_secure.xml'] = render({**secure_seed(), 'user_setup_complete': '1',
                                                  'lockscreen.disabled': '1'},
                                                 ids={'lockscreen.disabled': '2'}, **options)
        # Android 11 Settings.readComponentsLPr reads disabled-components/item,
        # not a component-filter element. This may still be ignored on first boot.
        payloads['package-restrictions.xml'] = (
            b"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n"
            b'<package-restrictions><pkg name="com.android.settings">'
            b'<disabled-components><item name="com.android.settings.FallbackHome" />'
            b'</disabled-components></pkg>'
            # Per-user PackageManager state parses `enabled` as an integer;
            # 2 is COMPONENT_ENABLED_STATE_DISABLED, not a boolean string.
            b'<pkg name="com.android.inputmethod.latin" enabled="2" />'
            b'</package-restrictions>\n')
    written = []
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        for name in payloads:
            guest = f'{USER_DIR}/{name}'
            data = payloads[name]
            staged = scratch / name
            staged.write_bytes(data)
            if exists(guest):
                run(f'rm {guest}', True)
            run(f'write {staged} {guest}', True)
            # Ownership the platform uses for files under a user directory.
            for command in (f'set_inode_field {guest} uid 1000',
                            f'set_inode_field {guest} gid 1000',
                            f'set_inode_field {guest} mode 0100600'):
                run(command, True)
            entry = {'path': guest, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            if keyguard_seed_diagnostic and name in ('settings_secure.xml', 'settings_global.xml'):
                label = scratch / 'system-data-label'
                label.write_bytes(b'u:object_r:system_data_file:s0\x00')
                run(f'ea_set -f {label} {guest} security.selinux', True)
                checklabel = scratch / ('label-' + name)
                run(f'ea_get -f {checklabel} {guest} security.selinux')
                stat = run('stat ' + guest)
                if (not checklabel.is_file() or checklabel.read_bytes() != label.read_bytes() or
                        'Mode:  0600' not in stat or 'User:  1000' not in stat or 'Group:  1000' not in stat):
                    raise ValueError('settings metadata readback failed: ' + guest)
                entry.update({'owner': '1000:1000', 'mode': '0600',
                              'security.selinux': 'u:object_r:system_data_file:s0'})
            check = scratch / ('check-' + name)
            run(f'dump {guest} {check}')
            if check.read_bytes() != data:
                raise ValueError('readback differs: ' + guest)
            written.append(entry)
    directories = {}
    for directory, (uid, gid, mode) in ownership.items():
        directories[directory] = {'uid': uid, 'gid': gid, 'mode': mode,
                                  'stat': _mode_line(run('stat ' + directory))}
    return {'schema': 1, 'image_sha256': _sha(image), 'files': written,
            'directories': directories,
            'provisioning_diagnostic': provisioning_diagnostic,
            'desktop_seed_diagnostic': desktop_seed_diagnostic,
            'animation_seed_diagnostic': animation_seed_diagnostic,
            'keyguard_seed_diagnostic': keyguard_seed_diagnostic,
            'android_id': secure_seed()['android_id'],
            'skips': 'SettingsProvider migrateAllLegacySettingsIfNeeded / '
                     'migrateLegacySettingsForUserIfNeededLocked',
            'scope': 'offline seed of user-0 settings state; it does not establish '
                     'that the framework boots, only that the one-time migration '
                     'it would otherwise run is skipped'}


def _mode_line(text):
    """The mode/owner line from `debugfs stat`, for the manifest."""
    for line in text.splitlines():
        if 'Mode:' in line and 'User:' in line:
            return ' '.join(line.split())
    return ''


def _sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='data partition image to seed in place')
    parser.add_argument('--manifest', required=True, help='JSON report to write')
    parser.add_argument('--provisioning-diagnostic', action='store_true',
                        help='Disposable pre-completed user setup experiment; not certification')
    parser.add_argument('--desktop-seed-diagnostic', action='store_true',
                        help='Fresh disposable data only; disable FallbackHome and seed animations; not certification')
    parser.add_argument('--animation-seed-diagnostic', action='store_true',
                        help='Fresh data only: seed global animation scales; not certification')
    parser.add_argument('--keyguard-seed-diagnostic', action='store_true',
                        help='Fresh animation seed only: request setup and lockscreen settings; runtime effect unverified')
    args = parser.parse_args()
    try:
        result = seed(args.image, provisioning_diagnostic=args.provisioning_diagnostic,
                      desktop_seed_diagnostic=args.desktop_seed_diagnostic,
                      animation_seed_diagnostic=args.animation_seed_diagnostic,
                      keyguard_seed_diagnostic=args.keyguard_seed_diagnostic)
    except Exception as error:  # the check annotation is the report; job logs may be unavailable
        print(f'::error::SEED_USER_STATE_FAILURE={type(error).__name__}: {error}', flush=True)
        raise
    Path(args.manifest).write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
