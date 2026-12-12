#!/bin/bash
# Lightsail launch script (user_data). Runs once as root at first boot.
#
# We deliberately do NOT use a #cloud-config here: Lightsail does not reliably
# apply cloud-init's ssh_authorized_keys / default-user modules, so the key
# never lands in admin's authorized_keys and Ansible can't connect. A plain
# bash script is the mechanism Lightsail runs dependably (and cloud-init, if
# present, also executes #! user-data scripts), so it works either way.
#
# Only the deploy key goes here. Secrets come with the Ansible run (#234):
# user_data is ForceNew, so a secret in it would rebuild the VM, and the
# database with it, whenever the secret changed. The heredoc is quoted
# ('PUBKEY') so the shell expands nothing inside it.
set -euo pipefail

# --- SSH access for Ansible (Debian's default Lightsail user is "admin") ---
install -d -m 0700 -o admin -g admin /home/admin/.ssh
cat > /home/admin/.ssh/authorized_keys <<'PUBKEY'
${public_key}
PUBKEY
chown admin:admin /home/admin/.ssh/authorized_keys
chmod 600 /home/admin/.ssh/authorized_keys
