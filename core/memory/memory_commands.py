
import re

from core.memory.memory_store import (
    save_memory,
    get_memories,
    get_relevant_memories,
    get_memory,
    update_memory,
    forget_memory,
    archive_memory,
    get_conflicting_memories,
)


def handle_memory_command(text):
    if not isinstance(text, str) or not text.strip():
        return None

    command = text.strip()
    lower = command.lower()

    # Explicit memory update.
    match = re.fullmatch(
        r"update memory\s+(\d+)\s+to\s+(.+)",
        command,
        re.IGNORECASE,
    )

    if match:
        memory_id = int(match.group(1))
        content = match.group(2).strip(" .")

        if not content:
            return "Please provide the updated memory."

        if not get_memory(memory_id):
            return f"I couldn't find memory {memory_id}."

        if update_memory(memory_id, content=content):
            return f"Memory {memory_id} has been updated."

        return (
            "I couldn't update that memory. "
            "The content may already exist or be invalid."
        )

    # Explicit memory save.
    prefixes = (
        "remember that ",
        "remember this ",
        "save this memory ",
        "remember ",
    )

    for prefix in prefixes:
        if lower.startswith(prefix):
            content = command[len(prefix):].strip(" .")

            if not content:
                return "What would you like me to remember?"

            saved = save_memory(
                content,
                category="general",
                importance=4,
                source="explicit_user",
            )

            if saved:
                return "Understood. I have saved that to memory."

            # Check whether the content already exists.
            existing = get_relevant_memories(content, limit=3)

            if any(
                item.get("content", "").lower() == content.lower()
                for item in existing
            ):
                return "That memory is already saved."

            return "I couldn't save that memory. Please try again."

    # Recall matching memories.
    recall_prefixes = (
        "what do you remember about ",
        "recall memory about ",
        "recall ",
    )

    for prefix in recall_prefixes:
        if lower.startswith(prefix):
            query = command[len(prefix):].strip(" ?.!")

            if not query:
                return "Tell me what topic you want me to recall."

            matches = get_relevant_memories(query, limit=5)

            if not matches:
                return "I couldn't find a matching saved memory."

            return "Here is what I remember:\n" + "\n".join(
                f"Memory {item['id']}: {item['content']}"
                for item in matches
            )

    # Delete only by explicit memory ID.
    match = re.fullmatch(
        r"forget memory(?: number)?\s+(\d+)[.!]?",
        lower,
    )

    if match:
        memory_id = int(match.group(1))

        if not get_memory(memory_id):
            return f"I couldn't find memory {memory_id}."

        if forget_memory(memory_id):
            return f"Memory {memory_id} has been deleted."

        return f"I couldn't delete memory {memory_id}."

    # Archive (soft-delete) a memory by ID.
    match = re.fullmatch(
        r"archive memory(?: number)?\s+(\d+)[.!]?",
        lower,
    )
    if match:
        memory_id = int(match.group(1))
        if not get_memory(memory_id):
            return f"I couldn't find memory {memory_id}."
        if archive_memory(memory_id):
            return f"Memory {memory_id} has been archived."
        return f"I couldn't archive memory {memory_id}."

    # Show conflicting memories awaiting review.
    if lower in ("show conflicting memories", "memory conflicts", "list memory conflicts"):
        conflicts = get_conflicting_memories(limit=10)
        if not conflicts:
            return "There are no conflicting memories right now."
        return "Conflicting memories needing review:\n" + "\n".join(
            f"Memory {item['id']} [{item['category']}]: {item['content']}"
            for item in conflicts
        )

    # List recent memories.
    if lower in ("list my memories", "show my memories"):
        memories = get_memories(10)

        if not memories:
            return "I don't have any saved memories."

        return "Your recent saved memories:\n" + "\n".join(
            f"Memory {item['id']} [{item['category']}]: "
            f"{item['content']}"
            for item in memories
        )

    return None
