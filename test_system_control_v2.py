from core.system_control_v2 import handle_system_command_v2

assert handle_system_command_v2("tell me a joke") is None
assert handle_system_command_v2("what is my favourite colour") is None
assert handle_system_command_v2("show me the weather") is None

print("COMMAND ROUTING TESTS PASSED")
