"""Sandbox launcher: python -m server.sandbox_exec '<config json>' <module> [args...]

Runs inside the clean environment prepared by server.sandbox. Stdlib + ctypes only (it must not import anything that
needs files outside the grants below). Order of the layers (each one is irreversible):

  1. process state: new session, close fds > 2, umask 077, cwd = rw dir
  2. rlimits
  3. PR_SET_NO_NEW_PRIVS
  4. Landlock: filesystem (read/exec allow-list + one rw dir), TCP bind/connect (no ports), signal and abstract-unix scoping
  5. seccomp: deny-list of dangerous syscalls (sockets, ptrace, exec, mount, namespaces, bpf, io_uring, ...)
  then the module (server.worker, server.measure, ...) runs in this same process via runpy, so no execve is ever needed
  after the filter is loaded. Any failure in strict mode exits with status 97 and "sandbox unavailable: ..." on stderr.
"""
import ctypes
import ctypes.util
import json
import os
import resource
import sys

EXIT_SANDBOX = 97

# ---------------------------------------------------------------- Landlock
SYS_LANDLOCK_CREATE, SYS_LANDLOCK_ADD, SYS_LANDLOCK_RESTRICT = 444, 445, 446
FS = dict(EXECUTE=1 << 0, WRITE_FILE=1 << 1, READ_FILE=1 << 2, READ_DIR=1 << 3, REMOVE_DIR=1 << 4, REMOVE_FILE=1 << 5,
          MAKE_CHAR=1 << 6, MAKE_DIR=1 << 7, MAKE_REG=1 << 8, MAKE_SOCK=1 << 9, MAKE_FIFO=1 << 10,
          MAKE_BLOCK=1 << 11, MAKE_SYM=1 << 12, REFER=1 << 13, TRUNCATE=1 << 14, IOCTL_DEV=1 << 15)
NET_BIND_TCP, NET_CONNECT_TCP = 1 << 0, 1 << 1
SCOPE_ABSTRACT_UNIX, SCOPE_SIGNAL = 1 << 0, 1 << 1
FS_BY_ABI = {1: 0x1FFF, 2: 0x1FFF | FS["REFER"], 3: 0x1FFF | FS["REFER"] | FS["TRUNCATE"]}
FILE_RIGHTS = FS["EXECUTE"] | FS["WRITE_FILE"] | FS["READ_FILE"] | FS["TRUNCATE"] | FS["IOCTL_DEV"]
READ = FS["READ_FILE"] | FS["READ_DIR"]
READ_EXEC = READ | FS["EXECUTE"]
WRITE_ALL = 0xFFFF   # everything handled


def fs_mask(abi):
    if abi >= 5:
        return FS_BY_ABI[3] | FS["IOCTL_DEV"]
    return FS_BY_ABI[min(max(abi, 1), 3)]


_libc = None


def libc():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
        _libc.syscall.restype = ctypes.c_long
    return _libc


def landlock_abi():
    r = libc().syscall(SYS_LANDLOCK_CREATE, None, 0, 1)   # LANDLOCK_CREATE_RULESET_VERSION
    return int(r) if r > 0 else 0


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def apply_landlock(rules):
    """rules: list of (path, rights) where rights are generic READ/READ_EXEC/WRITE_ALL masks (trimmed per ABI/type)."""
    abi = landlock_abi()
    if abi < 1:
        raise OSError("Landlock is not available (kernel or container runtime blocks it)")
    handled = fs_mask(abi)
    attr = _RulesetAttr(handled_access_fs=handled)
    size = 8
    if abi >= 4:
        attr.handled_access_net = NET_BIND_TCP | NET_CONNECT_TCP
        size = 16
    if abi >= 6:
        attr.scoped = SCOPE_ABSTRACT_UNIX | SCOPE_SIGNAL
        size = 24
    c = libc()
    fd = c.syscall(SYS_LANDLOCK_CREATE, ctypes.byref(attr), size, 0)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
    try:
        for path, rights in rules:
            try:
                pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue            # absent path: nothing to grant
            try:
                isdir = os.path.isdir(path)
                acc = rights & handled
                if not isdir:
                    acc &= FILE_RIGHTS
                if not acc:
                    continue
                pb = _PathBeneath(allowed_access=acc, parent_fd=pfd)
                if c.syscall(SYS_LANDLOCK_ADD, fd, 1, ctypes.byref(pb), 0) != 0:
                    raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for {path}")
            finally:
                os.close(pfd)
        if c.syscall(SYS_LANDLOCK_RESTRICT, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(fd)
    return abi


# ---------------------------------------------------------------- seccomp
SCMP_ACT_ALLOW = 0x7FFF0000
SCMP_ACT_KILL_PROCESS = 0x80000000
SCMP_FLTATR_ACT_BADARCH = 2
SCMP_CMP_NE, SCMP_CMP_EQ, SCMP_CMP_MASKED_EQ = 1, 4, 7


def errno_act(n):
    return 0x00050000 | (n & 0xFFFF)


class _Cmp(ctypes.Structure):
    _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int), ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]


DENY_EPERM = [
    "ptrace", "process_vm_readv", "process_vm_writev", "kcmp", "pidfd_open", "pidfd_getfd", "pidfd_send_signal",
    "mount", "umount", "umount2", "pivot_root", "chroot", "unshare", "setns",
    "fsopen", "fsconfig", "fsmount", "fspick", "move_mount", "open_tree", "mount_setattr",
    "bpf", "perf_event_open", "userfaultfd", "keyctl", "add_key", "request_key",
    "io_uring_setup", "io_uring_enter", "io_uring_register", "kexec_load", "kexec_file_load",
    "init_module", "finit_module", "delete_module", "acct", "swapon", "swapoff", "reboot", "syslog", "quotactl",
    "name_to_handle_at", "open_by_handle_at", "ioperm", "iopl", "process_madvise",
    # nothing may start another program once the worker runs
    "execve", "execveat",
    # every socket() family, including AF_UNIX: Landlock before ABI 9 cannot restrict connect() to a pathname unix
    # socket, so /run/user/1000/bus or the systemd private socket would be reachable
    "socket",
]
# CLONE_NEWNS, NEWCGROUP, NEWUTS, NEWIPC, NEWUSER, NEWPID, NEWNET, NEWTIME
CLONE_NS_FLAGS = [0x00020000, 0x02000000, 0x04000000, 0x08000000, 0x10000000, 0x20000000, 0x40000000, 0x80]


def apply_seccomp(allow_exec=False):
    path = ctypes.util.find_library("seccomp") or "libseccomp.so.2"
    lib = ctypes.CDLL(path, use_errno=True)
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint,
                                           ctypes.c_void_p]
    lib.seccomp_attr_set.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    if os.uname().machine != "x86_64":
        raise OSError("the seccomp profile is written for x86_64 only")
    ctx = lib.seccomp_init(SCMP_ACT_ALLOW)
    if not ctx:
        raise OSError("seccomp_init failed")

    def add(act, name, *cmps):
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr < 0:
            return
        arr = (_Cmp * max(1, len(cmps)))(*[_Cmp(*c) for c in cmps])
        rc = lib.seccomp_rule_add_array(ctx, act, nr, len(cmps), ctypes.cast(arr, ctypes.c_void_p))
        if rc != 0:
            raise OSError(-rc, f"seccomp_rule_add({name}) failed")

    try:
        lib.seccomp_attr_set(ctx, SCMP_FLTATR_ACT_BADARCH, SCMP_ACT_KILL_PROCESS)
        eperm = errno_act(1)
        for n in DENY_EPERM:
            if allow_exec and n in ("execve", "execveat"):
                continue            # a solver binary is started once from main(); nothing else is expected to exec
            add(eperm, n)
        # socketpair: only AF_UNIX (anonymous, cannot reach anything outside the process tree)
        add(eperm, "socketpair", (0, SCMP_CMP_NE, 1, 0))
        # clone with namespace flags; clone3 cannot be inspected, so ENOSYS makes glibc fall back to clone()
        for fl in CLONE_NS_FLAGS:
            add(eperm, "clone", (0, SCMP_CMP_MASKED_EQ, fl, fl))
        add(errno_act(38), "clone3")
        # personality: only PER_LINUX (0)
        add(eperm, "personality", (0, SCMP_CMP_NE, 0, 0))
        rc = lib.seccomp_load(ctx)
        if rc != 0:
            raise OSError(-rc, "seccomp_load failed")
    finally:
        lib.seccomp_release(ctx)
    return True


# ---------------------------------------------------------------- main
def fail(msg):
    sys.stderr.write(f"sandbox unavailable: {msg}\n")
    sys.stderr.flush()
    os._exit(EXIT_SANDBOX)


def confine(cfg, keep_fd=None):
    """Steps 1-5 for this process (irreversible). keep_fd: one descriptor that survives the close (warm worker)."""
    strict = cfg.get("strict", True)
    rw = cfg["rw"]
    # 1. process state
    try:
        os.setsid()
    except OSError:
        pass
    if keep_fd is None:
        os.closerange(3, 65536)
    else:
        os.closerange(3, keep_fd)
        os.closerange(keep_fd + 1, 65536)
    os.umask(0o077)
    os.chdir(rw)
    # 2. rlimits
    as_b = int(cfg["as_mb"]) * 1024 * 1024
    for lim, val in ((resource.RLIMIT_AS, (as_b, as_b)),
                     (resource.RLIMIT_CPU, (cfg["cpu_s"], cfg["cpu_s"] + 30)),
                     (resource.RLIMIT_NOFILE, (256, 256)),
                     (resource.RLIMIT_FSIZE, (512 << 20, 512 << 20)),
                     (resource.RLIMIT_CORE, (0, 0))):
        resource.setrlimit(lim, val)
    if cfg.get("enforce", True):
        try:
            # 3. no_new_privs
            if libc().prctl(38, 1, 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")
            # 4. Landlock
            rules = [(p, READ_EXEC) for p in cfg["ro"]] + [(p, READ) for p in cfg.get("ro_data", [])]
            rules += [(p, WRITE_ALL) for p in cfg["rw_paths"]]
            rules += [(p, FS["READ_FILE"] | (FS["WRITE_FILE"] if p == "/dev/null" else 0)) for p in cfg.get("dev", [])]
            apply_landlock(rules)
            # 5. seccomp
            apply_seccomp(bool(cfg.get("exec")))
        except BaseException as ex:
            if strict:
                fail(f"{type(ex).__name__}: {ex}")
            sys.stderr.write(f"WARNING sandbox layer failed (CLAD_SANDBOX is not strict): {ex}\n")


def run_module(module, args):
    import runpy
    sys.argv = [module] + args
    runpy.run_module(module, run_name="__main__", alter_sys=True)


def main():
    cfg = json.loads(sys.argv[1])
    module, args = sys.argv[2], sys.argv[3:]
    confine(cfg)
    if cfg.get("exec"):
        argv = cfg["exec"]
        try:
            os.execve(argv[0], argv, cfg.get("exec_env") or {})
        except OSError as ex:
            fail(f"cannot start {argv[0]}: {ex}")
    run_module(module, args)


if __name__ == "__main__":
    main()
