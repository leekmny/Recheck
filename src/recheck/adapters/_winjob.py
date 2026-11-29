"""Windows 10+ atomic job assignment and explicit standard-handle inheritance."""

import ctypes as C
import msvcrt
import os
import subprocess
import threading
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as W


class Limits(C.Structure):
    _fields_ = [
        ("process_time", C.c_int64),
        ("job_time", C.c_int64),
        ("flags", W.DWORD),
        ("min_working_set", C.c_size_t),
        ("max_working_set", C.c_size_t),
        ("active_processes", W.DWORD),
        ("affinity", C.c_size_t),
        ("priority", W.DWORD),
        ("scheduling", W.DWORD),
    ]


class ExtendedLimits(C.Structure):
    _fields_ = [("basic", Limits), ("io", C.c_uint64 * 6), ("memory", C.c_size_t * 4)]


class Startup(C.Structure):
    _fields_ = [
        ("cb", W.DWORD),
        ("reserved", W.LPWSTR),
        ("desktop", W.LPWSTR),
        ("title", W.LPWSTR),
        ("x", W.DWORD),
        ("y", W.DWORD),
        ("xs", W.DWORD),
        ("ys", W.DWORD),
        ("xc", W.DWORD),
        ("yc", W.DWORD),
        ("fill", W.DWORD),
        ("flags", W.DWORD),
        ("show", W.WORD),
        ("reserved_size", W.WORD),
        ("reserved_ptr", C.c_void_p),
        ("stdin", W.HANDLE),
        ("stdout", W.HANDLE),
        ("stderr", W.HANDLE),
        ("attributes", C.c_void_p),
    ]


class ProcessInfo(C.Structure):
    _fields_ = [
        ("process", W.HANDLE),
        ("thread", W.HANDLE),
        ("pid", W.DWORD),
        ("tid", W.DWORD),
    ]


kernel = C.WinDLL("kernel32", use_last_error=True)


def winapi(name, result, *args):
    fn = getattr(kernel, name)
    fn.restype = result
    fn.argtypes = args
    return fn


create_job = winapi("CreateJobObjectW", W.HANDLE, C.c_void_p, W.LPCWSTR)
set_job = winapi(
    "SetInformationJobObject", W.BOOL, W.HANDLE, C.c_int, C.c_void_p, W.DWORD
)
close = winapi("CloseHandle", W.BOOL, W.HANDLE)
init_attrs = winapi(
    "InitializeProcThreadAttributeList",
    W.BOOL,
    C.c_void_p,
    W.DWORD,
    W.DWORD,
    C.POINTER(C.c_size_t),
)
update_attr = winapi(
    "UpdateProcThreadAttribute",
    W.BOOL,
    C.c_void_p,
    W.DWORD,
    C.c_size_t,
    C.c_void_p,
    C.c_size_t,
    C.c_void_p,
    C.c_void_p,
)
delete_attrs = winapi("DeleteProcThreadAttributeList", None, C.c_void_p)
create_process = winapi(
    "CreateProcessW",
    W.BOOL,
    W.LPCWSTR,
    W.LPWSTR,
    C.c_void_p,
    C.c_void_p,
    W.BOOL,
    W.DWORD,
    C.c_void_p,
    W.LPCWSTR,
    C.POINTER(Startup),
    C.POINTER(ProcessInfo),
)
wait_process = winapi("WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
exit_code = winapi("GetExitCodeProcess", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
get_dll_dir = winapi("GetDllDirectoryW", W.DWORD, W.DWORD, W.LPWSTR)
set_dll_dir = winapi("SetDllDirectoryW", W.BOOL, W.LPCWSTR)
launch_lock = threading.Lock()


def checked(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


@contextmanager
def loader_environment(reset_dll_directory):
    # SetDllDirectoryW changes process-wide state. Serialize all our launches.
    with launch_lock:
        if not reset_dll_directory:
            yield
            return
        previous = C.create_unicode_buffer(32768)
        count = get_dll_dir(len(previous), previous)
        if count >= len(previous):
            raise OSError("DLL search directory exceeds Windows path limit")
        checked(set_dll_dir(None))
        try:
            yield
        finally:
            checked(set_dll_dir(previous.value or None))


class Child:
    def __init__(self, argv, cwd, env, reset_dll_directory=False):
        with ExitStack() as owned, ExitStack() as startup:
            job = checked(create_job(None, None))
            self.job = job
            owned.callback(self.end_tree)
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            checked(set_job(job, 9, C.byref(limits), C.sizeof(limits)))
            handles = []
            for index, name in enumerate(("stdin", "stdout", "stderr")):
                read, write = os.pipe()
                parent_fd, child_fd = (write, read) if index == 0 else (read, write)
                startup.callback(os.close, child_fd)
                stream = owned.enter_context(
                    os.fdopen(parent_fd, "wb" if index == 0 else "rb", buffering=0)
                )
                setattr(self, name, stream)
                handle = msvcrt.get_osfhandle(child_fd)
                os.set_handle_inheritable(handle, True)
                handles.append(handle)
            count = C.c_size_t()
            init_attrs(None, 2, 0, C.byref(count))
            attributes = C.create_string_buffer(count.value)
            checked(init_attrs(attributes, 2, 0, C.byref(count)))
            startup.callback(delete_attrs, attributes)
            jobs = (W.HANDLE * 1)(job)
            streams = (W.HANDLE * 3)(*handles)
            # PROC_THREAD_ATTRIBUTE_JOB_LIST joins the job inside CreateProcessW.
            for key, values in ((0x2000D, jobs), (0x20002, streams)):
                checked(
                    update_attr(
                        attributes, 0, key, values, C.sizeof(values), None, None
                    )
                )
            si = Startup()
            si.cb, si.flags = C.sizeof(si), 0x100  # STARTF_USESTDHANDLES
            si.stdin, si.stdout, si.stderr = handles
            si.attributes = C.cast(attributes, C.c_void_p)
            pi = ProcessInfo()
            flags = 0x80000 | subprocess.CREATE_NO_WINDOW | 0x400
            block = None
            if env is not None:
                pairs = sorted(env.items(), key=lambda p: p[0].upper())
                block = C.create_unicode_buffer(
                    "\0".join(f"{k}={v}" for k, v in pairs) + "\0"
                )
            command = C.create_unicode_buffer(subprocess.list2cmdline(argv))
            with loader_environment(reset_dll_directory):
                checked(
                    create_process(
                        argv[0],
                        command,
                        None,
                        None,
                        True,
                        flags,
                        block,
                        cwd,
                        C.byref(si),
                        C.byref(pi),
                    )
                )
                close(pi.thread)
                owned.callback(close, pi.process)
            self.process, self.resources = pi.process, owned.pop_all()

    def poll(self):
        state = wait_process(self.process, 0)
        if state == 258:
            return None
        if state != 0:
            raise C.WinError(C.get_last_error())
        result = W.DWORD()
        checked(exit_code(self.process, C.byref(result)))
        return result.value

    def end_tree(self):
        # Terminate descendants even after the main child has returned.
        if self.job:
            close(self.job)
            self.job = None

    def finish(self):
        wait_process(self.process, 1500)
        self.resources.close()
