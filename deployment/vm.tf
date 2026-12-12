resource "aws_lightsail_instance" "debian_vm" {
  name              = "debian-vm"
  availability_zone = var.availability_zone
  blueprint_id      = "debian_13"
  bundle_id         = "small_3_1"

  # A plain bash launch script (NOT #cloud-config) that only authorizes the
  # deploy SSH key, so Ansible can connect. Everything else — Docker, config,
  # secrets and the docker compose stack — is done by the Ansible playbook
  # (deployment/ansible/), which runs as a separate CI step.
  #
  # Why not cloud-init: Lightsail does not reliably apply cloud-init's
  # ssh_authorized_keys / default-user modules, so a valid #cloud-config leaves
  # admin's authorized_keys empty and Ansible's SSH wait loop never connects
  # (Permission denied (publickey), even on a freshly built VM). The script
  # writes the key into /home/admin/.ssh directly.
  #
  # Secrets don't travel here (#234). user_data is ForceNew, and Postgres
  # lives on this VM's disk, so anything in user_data that changes destroys
  # the database with the VM. The secrets reach the VM through the Ansible run
  # instead (the vault_ciphertext output), and a new or rotated secret is just
  # a re-run of the playbook.
  user_data = templatefile("${path.module}/templates/user-data.sh.tpl", {
    public_key = trimspace(tls_private_key.vm_key.public_key_openssh)
  })

  lifecycle {
    # Never replace the VM over user_data. Older configs baked the secrets in
    # here, and the running instance still has that first launch script, which
    # no longer matches; without this, the first apply of the new script
    # would rebuild the VM. A new launch script reaches only VMs created
    # after it (destroy, or a new instance), which is all it can affect anyway:
    # it runs once, at first boot.
    #
    # Two consequences. The deploy key below is fixed for the VM's life: if
    # tls_private_key.vm_key is ever regenerated, the VM never gets the new
    # one, so add its public key to admin's authorized_keys by hand (an
    # operator key from group_vars still logs in) before the next deploy.
    # And a VM built before #234 keeps its first launch script, the vault
    # ciphertext of that day's secrets included, in instance metadata and in
    # Terraform state. It's unreadable without ANSIBLE_VAULT_PASSWORD; change
    # that password if those secrets must become unreadable.
    ignore_changes = [user_data]
  }

  tags = {
    Name = "debian-vm"
  }
}
