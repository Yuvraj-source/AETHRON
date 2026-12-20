from core.memory.memory_commands import handle_memory_command
from core.memory.memory_store import get_memories

print("\n=== VOICE MEMORY COMMAND TEST ===")

marker = "AETHRON voice command verification marker"
response = handle_memory_command("Remember that " + marker)
assert response and "saved" in response.lower(), response
print("PASS: Remember command")

response = handle_memory_command("What do you remember about AETHRON?")
assert response and marker in response, response
print("PASS: Recall command")

target = next(
    item for item in get_memories(500)
    if item["content"] == marker
)

response = handle_memory_command(
    f"Forget memory {target['id']}"
)
assert response and "deleted" in response.lower(), response
print("PASS: Forget command")

response = handle_memory_command("What is the weather?")
assert response is None
print("PASS: Normal questions are passed to AI")

print("\nVOICE MEMORY COMMAND TEST PASSED")
