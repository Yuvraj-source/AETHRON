from core.memory.memory_store import (
    save_memory,
    get_memories,
    get_relevant_memories,
    forget_memory,
)

print("\n=== AETHRON MEMORY V2 TEST ===")

marker = "AETHRON memory v2 temporary verification record"
save_memory(marker, "project")

memories = get_memories()
assert any(item["content"] == marker for item in memories), \
    "Memory save/retrieval failed."

relevant = get_relevant_memories("Tell me about my AETHRON project", 5)
assert any(item["content"] == marker for item in relevant), \
    "Relevant memory retrieval failed."

target = next(item for item in memories if item["content"] == marker)
forget_memory(target["id"])

assert not any(
    item["content"] == marker for item in get_memories()
), "Memory deletion failed."

print("PASS: Memory save")
print("PASS: Memory retrieval")
print("PASS: Relevant memory search")
print("PASS: Memory deletion")
print("\nAETHRON MEMORY V2 TEST PASSED")
