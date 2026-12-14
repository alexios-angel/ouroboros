/* Asks WMI which system this is, as an inventory tool would, and asks for a
   class no machine has. Exits with the number of the first check that failed
   (0 when all hold) on a machine with no WMI data, which is what the emulator
   is; on a real machine check 6 differs. Harmless: it only reads. */
#define COBJMACROS
#include <windows.h>
#include <wbemidl.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static const GUID nobody = {0x11111111, 0x2222, 0x3333, {1, 2, 3, 4, 5, 6, 7, 8}};

int main(void) {
  IWbemLocator *locator = NULL;
  IWbemServices *services = NULL;
  IEnumWbemClassObject *rows = NULL;
  IWbemClassObject *row = NULL;
  IUnknown *other = NULL;
  ULONG got = 7;

  CHECK(1, SUCCEEDED(CoInitializeEx(NULL, COINIT_MULTITHREADED)));
  CHECK(2, CoCreateInstance(&nobody, NULL, CLSCTX_INPROC_SERVER, &IID_IUnknown,
                            (void **)&other) == REGDB_E_CLASSNOTREG && other == NULL);
  CHECK(3, SUCCEEDED(CoCreateInstance(&CLSID_WbemLocator, NULL, CLSCTX_INPROC_SERVER,
                                      &IID_IWbemLocator, (void **)&locator)) && locator);
  BSTR space = SysAllocString(L"ROOT\\CIMV2");
  CHECK(4, SysStringLen(space) == 10);
  CHECK(5, SUCCEEDED(IWbemLocator_ConnectServer(locator, space, NULL, NULL, NULL, 0, NULL,
                                                NULL, &services)) && services);
  BSTR language = SysAllocString(L"WQL");
  BSTR query = SysAllocString(L"SELECT Caption FROM Win32_OperatingSystem");
  CHECK(6, SUCCEEDED(IWbemServices_ExecQuery(services, language, query,
                                             WBEM_FLAG_FORWARD_ONLY, NULL, &rows)) && rows);
  CHECK(7, IEnumWbemClassObject_Next(rows, WBEM_INFINITE, 1, &row, &got) == WBEM_S_FALSE
           && got == 0);
  CHECK(8, IEnumWbemClassObject_Skip(rows, 0, 1) == E_NOTIMPL);
  CHECK(9, SUCCEEDED(IWbemServices_QueryInterface(services, &IID_IUnknown, (void **)&other))
           && other == (IUnknown *)services);
  IEnumWbemClassObject_Release(rows);
  IWbemServices_Release(services);
  IWbemLocator_Release(locator);
  SysFreeString(query);
  SysFreeString(language);
  SysFreeString(space);
  CoUninitialize();
  return 0;
}
