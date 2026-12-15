/* SeedScout.exe - launcher of Civ6 Seed Scout (刷图器), the offline Civilization VI map roller.
 *
 * Starts  <exe dir>\runtime\python.exe <exe dir>\engine\mapgen\app\server.py --open
 * in this console window, with a clean Python environment (PYTHONHOME / PYTHONPATH / PYTHONSTARTUP / PYTHONOPTIMIZE / PYTHONWARNINGS removed,
 * user site-packages off), inside a Windows job object that kills the server AND every worker process it started
 * when this window is closed (or this launcher ends for any reason).
 *
 * Build (MSVC x64):  cl /nologo /utf-8 /O2 /W4 /DUNICODE /D_UNICODE SeedScout.c /link /SUBSYSTEM:CONSOLE kernel32.lib user32.lib
 * MIT licence, see LICENSE.
 */
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#define MAXP 32768

static void fail(const wchar_t *msg, const wchar_t *detail)
{
    wchar_t buf[4096];
    _snwprintf_s(buf, 4096, _TRUNCATE, L"%s\n\n%s", msg, detail ? detail : L"");
    fwprintf(stderr, L"%s\n", buf);
    MessageBoxW(NULL, buf, L"Civ6 Seed Scout", MB_OK | MB_ICONERROR);
}

static int exists(const wchar_t *p)
{
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

int wmain(int argc, wchar_t **argv)
{
    static wchar_t self[MAXP], dir[MAXP], py[MAXP], server[MAXP], cmd[MAXP * 2 + 64];
    DWORD n = GetModuleFileNameW(NULL, self, MAXP);
    if (n == 0 || n >= MAXP) {
        fail(L"Cannot determine the program location.", NULL);
        return 1;
    }
    wcscpy_s(dir, MAXP, self);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;
    _snwprintf_s(py, MAXP, _TRUNCATE, L"%s\\runtime\\python.exe", dir);
    _snwprintf_s(server, MAXP, _TRUNCATE, L"%s\\engine\\mapgen\\app\\server.py", dir);
    if (!exists(py) || !exists(server)) {
        fail(L"Files are missing. Unpack the whole ZIP (keep the folder structure) and start SeedScout.exe from "
             L"the unpacked folder.\n文件不完整：请完整解压 ZIP（保持目录结构），再从解压后的文件夹运行 SeedScout.exe。",
             !exists(py) ? py : server);
        return 1;
    }

    /* clean Python environment for the server and everything it starts */
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    SetEnvironmentVariableW(L"PYTHONSTARTUP", NULL);
    SetEnvironmentVariableW(L"PYTHONEXECUTABLE", NULL);
    SetEnvironmentVariableW(L"PYTHONOPTIMIZE", NULL);     /* -O would strip assert checks */
    SetEnvironmentVariableW(L"PYTHONWARNINGS", NULL);
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONDONTWRITEBYTECODE", L"1");

    SetConsoleOutputCP(CP_UTF8);
    SetConsoleTitleW(L"Civ6 Seed Scout / 刷图器 - close this window to quit / 关闭此窗口即退出");
    wprintf(L"Civ6 Seed Scout (刷图器)\n");

    /* extra arguments are passed on to server.py (e.g. --port 8765) */
    int k = _snwprintf_s(cmd, MAXP * 2 + 64, _TRUNCATE, L"\"%s\" \"%s\" --open", py, server);
    for (int i = 1; i < argc && k > 0; i++) {
        int m = _snwprintf_s(cmd + k, MAXP * 2 + 64 - k, _TRUNCATE, L" \"%s\"", argv[i]);
        if (m < 0) break;
        k += m;
    }

    HANDLE job = CreateJobObjectW(NULL, NULL);
    if (job) {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION li;
        ZeroMemory(&li, sizeof(li));
        li.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(job, JobObjectExtendedLimitInformation, &li, sizeof(li));
    }

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));
    if (!CreateProcessW(py, cmd, NULL, NULL, FALSE, CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT, NULL, dir, &si, &pi)) {
        wchar_t err[64];
        _snwprintf_s(err, 64, _TRUNCATE, L"CreateProcess error %lu", GetLastError());
        fail(L"Could not start the bundled Python. / 无法启动自带的 Python。", err);
        return 1;
    }
    if (job && !AssignProcessToJobObject(job, pi.hProcess)) {
        /* nested jobs are allowed on Windows 8+; if this still fails the server runs without the safety net */
        CloseHandle(job);
        job = NULL;
    }
    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD rc = 0;
    GetExitCodeProcess(pi.hProcess, &rc);
    CloseHandle(pi.hProcess);
    if (rc != 0 && rc != 0xC000013A /* Ctrl+C */) {
        wprintf(L"\nThe server stopped with exit code %lu. Press Enter to close. / 服务异常退出（%lu），按回车关闭。\n", rc, rc);
        getwchar();
    }
    if (job) CloseHandle(job);   /* KILL_ON_JOB_CLOSE: ends any worker that is still running */
    return (int)rc;
}
