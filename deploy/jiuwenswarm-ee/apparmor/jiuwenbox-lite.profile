# AppArmor profile for the jiuwenbox-lite sandbox sidecar.
# A named profile is required on clusters where
# kernel.apparmor_restrict_unprivileged_userns=1: an unconfined process that
# creates a user namespace is silently downgraded and can no longer mount a
# fresh procfs. The named profile explicitly grants mount/pivot_root/capability
# so bubblewrap can assemble and pivot into the sandbox rootfs.
abi <abi/3.0>,

include <tunables/global>

profile jiuwenbox-lite flags=(attach_disconnected,mediate_deleted) {
  include <abstractions/base>

  network,
  capability,
  file,

  # bubblewrap unmounts, mounts and pivot_root into the new rootfs.
  umount,
  mount,
  pivot_root,

  # Signals/ptrace between box-server (unconfined / runc / crun) and the
  # sandboxed children, and between processes inside this profile.
  signal (receive) peer=unconfined,
  signal (receive) peer=runc,
  signal (receive) peer=crun,
  signal (send,receive) peer=jiuwenbox-lite,
  ptrace (trace,tracedby,read,readby) peer=jiuwenbox-lite,
}
