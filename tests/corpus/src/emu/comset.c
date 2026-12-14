/* Sets things up through COM the way an installer does: a shortcut, a
   scheduled task, a firewall setting and a program started through WMI.
   Exits with the number of the first check that failed (0 when all hold) on
   a machine that says yes to everything and does nothing, which is what the
   emulator is. It is never run. On a real machine it would write one
   shortcut beside itself, only validate its task (TASK_VALIDATE_ONLY),
   switch the firewall on, and start Notepad. */
#define COBJMACROS
#include <windows.h>
#include <shlobj.h>
#include <taskschd.h>
#include <wbemidl.h>
/* No import library carries the firewall's identifiers, so they are defined here. */
#include <initguid.h>
#include <netfw.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static VARIANT text(const wchar_t *value) {
  VARIANT v;
  VariantInit(&v);
  V_VT(&v) = VT_BSTR;
  V_BSTR(&v) = SysAllocString(value);
  return v;
}

static int shortcut(void) {
  IShellLinkW *link = NULL;
  IPersistFile *file = NULL, *again = NULL;
  IShellLinkW *back = NULL;
  IUnknown *one = NULL, *two = NULL;
  IWbemLocator *wrong = (IWbemLocator *)1;

  CHECK(10, SUCCEEDED(CoCreateInstance(&CLSID_ShellLink, NULL, CLSCTX_INPROC_SERVER,
                                       &IID_IShellLinkW, (void **)&link)) && link);
  CHECK(11, SUCCEEDED(IShellLinkW_SetPath(link, L"C:\\Windows\\notepad.exe")));
  CHECK(12, SUCCEEDED(IShellLinkW_SetArguments(link, L"readme.txt")));
  CHECK(13, SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IPersistFile, (void **)&file))
            && file && (void *)file != (void *)link);
  CHECK(14, SUCCEEDED(IPersistFile_QueryInterface(file, &IID_IShellLinkW, (void **)&back))
            && back == link);
  CHECK(15, SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IPersistFile, (void **)&again))
            && again == file);
  /* However an object is reached, asked for IUnknown it is the same pointer. */
  CHECK(16, SUCCEEDED(IShellLinkW_QueryInterface(link, &IID_IUnknown, (void **)&one))
            && SUCCEEDED(IPersistFile_QueryInterface(file, &IID_IUnknown, (void **)&two))
            && one == two);
  CHECK(17, IShellLinkW_QueryInterface(link, &IID_IWbemLocator, (void **)&wrong)
            == E_NOINTERFACE && wrong == NULL);
  CHECK(18, SUCCEEDED(IPersistFile_Save(file, L"ouro-fixture.lnk", TRUE)));
  return 0;
}

static int task(void) {
  ITaskService *service = NULL;
  ITaskFolder *folder = NULL;
  ITaskDefinition *definition = NULL;
  IActionCollection *actions = NULL, *same = NULL;
  IAction *action = NULL;
  IExecAction *exec = NULL;
  ITriggerCollection *triggers = NULL;
  ITrigger *trigger = NULL;
  ILogonTrigger *logon = NULL;
  ITimeTrigger *timed = (ITimeTrigger *)1;
  IRegisteredTask *registered = NULL;
  VARIANT none;
  VariantInit(&none);

  CHECK(20, SUCCEEDED(CoCreateInstance(&CLSID_TaskScheduler, NULL, CLSCTX_INPROC_SERVER,
                                       &IID_ITaskService, (void **)&service)) && service);
  /* Four VARIANTs by value: on 32 bits they take sixteen stack words, not four. */
  CHECK(21, SUCCEEDED(ITaskService_Connect(service, none, none, none, none)));
  BSTR root = SysAllocString(L"\\");
  CHECK(22, SUCCEEDED(ITaskService_GetFolder(service, root, &folder)) && folder);
  CHECK(23, SUCCEEDED(ITaskService_NewTask(service, 0, &definition)) && definition);
  CHECK(24, SUCCEEDED(ITaskDefinition_get_Actions(definition, &actions)) && actions);
  CHECK(25, SUCCEEDED(ITaskDefinition_get_Actions(definition, &same)) && same == actions);
  CHECK(26, SUCCEEDED(IActionCollection_Create(actions, TASK_ACTION_EXEC, &action)) && action);
  CHECK(27, SUCCEEDED(IAction_QueryInterface(action, &IID_IExecAction, (void **)&exec))
            && exec);
  BSTR path = SysAllocString(L"C:\\Windows\\notepad.exe");
  CHECK(28, SUCCEEDED(IExecAction_put_Path(exec, path)));
  CHECK(29, SUCCEEDED(ITaskDefinition_get_Triggers(definition, &triggers)) && triggers);
  CHECK(30, SUCCEEDED(ITriggerCollection_Create(triggers, TASK_TRIGGER_LOGON, &trigger))
            && trigger);
  CHECK(31, SUCCEEDED(ITrigger_QueryInterface(trigger, &IID_ILogonTrigger, (void **)&logon))
            && logon);
  CHECK(32, ITrigger_QueryInterface(trigger, &IID_ITimeTrigger, (void **)&timed)
            == E_NOINTERFACE && timed == NULL);
  BSTR name = SysAllocString(L"ouro fixture");
  VARIANT sddl = text(L"");
  /* The object asked for comes after three VARIANTs passed by value. */
  CHECK(33, SUCCEEDED(ITaskFolder_RegisterTaskDefinition(
                folder, name, definition, TASK_VALIDATE_ONLY, none, none,
                TASK_LOGON_INTERACTIVE_TOKEN, sddl, &registered)) && registered);
  CHECK(34, ITaskFolder_DeleteTask(folder, name, 0) == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND));
  return 0;
}

static int firewall(void) {
  INetFwPolicy2 *policy = NULL;
  INetFwRules *rules = NULL;
  INetFwRule *rule = NULL;

  CHECK(40, SUCCEEDED(CoCreateInstance(&CLSID_NetFwPolicy2, NULL, CLSCTX_INPROC_SERVER,
                                       &IID_INetFwPolicy2, (void **)&policy)) && policy);
  CHECK(41, SUCCEEDED(INetFwPolicy2_put_FirewallEnabled(policy, NET_FW_PROFILE2_PRIVATE,
                                                        VARIANT_TRUE)));
  CHECK(42, SUCCEEDED(INetFwPolicy2_get_Rules(policy, &rules)) && rules);
  CHECK(43, SUCCEEDED(CoCreateInstance(&CLSID_NetFwRule, NULL, CLSCTX_INPROC_SERVER,
                                       &IID_INetFwRule, (void **)&rule)) && rule);
  BSTR name = SysAllocString(L"ouro fixture");
  CHECK(44, SUCCEEDED(INetFwRule_put_Name(rule, name)));
  CHECK(45, SUCCEEDED(INetFwRules_Remove(rules, name)));
  return 0;
}

static int wmi(void) {
  IWbemLocator *locator = NULL;
  IWbemServices *services = NULL;
  IWbemClassObject *process = NULL, *signature = NULL, *given = NULL, *result = NULL;
  VARIANT answer;

  CHECK(50, SUCCEEDED(CoCreateInstance(&CLSID_WbemLocator, NULL, CLSCTX_INPROC_SERVER,
                                       &IID_IWbemLocator, (void **)&locator)) && locator);
  BSTR space = SysAllocString(L"ROOT\\CIMV2");
  CHECK(51, SUCCEEDED(IWbemLocator_ConnectServer(locator, space, NULL, NULL, NULL, 0, NULL,
                                                 NULL, &services)) && services);
  BSTR class = SysAllocString(L"Win32_Process");
  BSTR method = SysAllocString(L"Create");
  CHECK(52, SUCCEEDED(IWbemServices_GetObject(services, class, 0, NULL, &process, NULL))
            && process);
  CHECK(53, SUCCEEDED(IWbemClassObject_GetMethod(process, method, 0, &signature, NULL))
            && signature);
  CHECK(54, SUCCEEDED(IWbemClassObject_SpawnInstance(signature, 0, &given)) && given);
  VARIANT line = text(L"notepad.exe");
  CHECK(55, SUCCEEDED(IWbemClassObject_Put(given, L"CommandLine", 0, &line, 0)));
  CHECK(56, SUCCEEDED(IWbemServices_ExecMethod(services, class, method, 0, NULL, given,
                                               &result, NULL)) && result);
  VariantInit(&answer);
  CHECK(57, SUCCEEDED(IWbemClassObject_Get(result, L"ReturnValue", 0, &answer, NULL, NULL))
            && V_VT(&answer) == VT_I4 && V_I4(&answer) == 0);
  CHECK(58, IWbemClassObject_Get(result, L"ProcessId", 0, &answer, NULL, NULL)
            == WBEM_E_NOT_FOUND);
  return 0;
}

int main(void) {
  int failed;
  CHECK(1, SUCCEEDED(CoInitializeEx(NULL, COINIT_MULTITHREADED)));
  if ((failed = shortcut()) || (failed = task()) || (failed = firewall()) || (failed = wmi()))
    return failed;
  CoUninitialize();
  return 0;
}
