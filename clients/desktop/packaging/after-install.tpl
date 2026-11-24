#!/bin/bash

if type update-alternatives 2>/dev/null >&1; then
    # Remove previous link if it doesn't use update-alternatives
    if [ -L '/usr/bin/${executable}' -a -e '/usr/bin/${executable}' -a "`readlink '/usr/bin/${executable}'`" != '/etc/alternatives/${executable}' ]; then
        rm -f '/usr/bin/${executable}'
    fi
    update-alternatives --install '/usr/bin/${executable}' '${executable}' '/opt/${sanitizedProductName}/${executable}' 100 || ln -sf '/opt/${sanitizedProductName}/${executable}' '/usr/bin/${executable}'
else
    ln -sf '/opt/${sanitizedProductName}/${executable}' '/usr/bin/${executable}'
fi

# Always make the Chromium sandbox helper setuid root. Chromium prefers the
# user-namespace sandbox and only uses this helper when that is unavailable,
# so this never weakens confinement. electron-builder's stock script skips the
# chmod whenever `unshare --user true` succeeds, which is also true on hosts
# that restrict unprivileged user namespaces through AppArmor (Ubuntu 24.04+);
# there the app would abort at start-up ("SUID sandbox helper ... not
# configured correctly"). --no-sandbox is never used.
chmod 4755 '/opt/${sanitizedProductName}/chrome-sandbox'

if hash update-mime-database 2>/dev/null; then
    update-mime-database /usr/share/mime || true
fi

if hash update-desktop-database 2>/dev/null; then
    update-desktop-database /usr/share/applications || true
fi
