/* RECVX Data Builder launcher: starts the bundled Python with the tool's window. */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

#define TITLE L"RECVX Data Builder"
#define MAX_LONG_PATH 32768

static int fail(const wchar_t *message)
{
    MessageBoxW(NULL, message, TITLE, MB_OK | MB_ICONERROR);
    return 1;
}

static int exists(const wchar_t *path)
{
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR arguments, int show)
{
    static wchar_t dir[MAX_LONG_PATH], python[MAX_LONG_PATH], script[MAX_LONG_PATH];
    static wchar_t command[MAX_LONG_PATH * 2];
    STARTUPINFOW startup;
    PROCESS_INFORMATION process;
    DWORD length;
    wchar_t *slash;
    (void)instance; (void)previous; (void)show;

    length = GetModuleFileNameW(NULL, dir, MAX_LONG_PATH);
    if (length == 0 || length >= MAX_LONG_PATH || !(slash = wcsrchr(dir, L'\\')))
        return fail(L"Could not find the program folder.");
    *slash = L'\0';

    if (swprintf(python, MAX_LONG_PATH, L"%ls\\runtime\\pythonw.exe", dir) < 0 ||
        swprintf(script, MAX_LONG_PATH, L"%ls\\app\\data_builder.py", dir) < 0)
        return fail(L"The program folder path is too long.");
    if (!exists(python) || !exists(script))
        return fail(L"Some program files are missing.\n\n"
                    L"Extract the whole zip file to a folder first (right-click it and choose "
                    L"\"Extract All\"), then run RECVX Data Builder.exe from that folder.");

    if (swprintf(command, MAX_LONG_PATH * 2, L"\"%ls\" \"%ls\" %ls", python, script,
                 arguments ? arguments : L"") < 0)
        return fail(L"The command line is too long.");

    ZeroMemory(&startup, sizeof startup);
    startup.cb = sizeof startup;
    if (!CreateProcessW(python, command, NULL, NULL, FALSE, 0, NULL, dir, &startup, &process)) {
        wchar_t message[512];
        swprintf(message, 512, L"Could not start the bundled Python (error %lu).\n\n"
                 L"If your antivirus quarantined files, restore them or extract the zip again.",
                 GetLastError());
        return fail(message);
    }
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return 0;
}
