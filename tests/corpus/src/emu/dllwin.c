/* A harmless library: its entry notes that it was attached, and one export tells. */
#include <windows.h>

static int attached;

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH && self == GetModuleHandleA("dllwin.O1.dll")) {
        attached = 1;
        CreateMutexA(NULL, FALSE, "dllwin-attached");
    }
    return TRUE;
}

__declspec(dllexport) int answer(void)
{
    return attached ? 42 : 7;
}
