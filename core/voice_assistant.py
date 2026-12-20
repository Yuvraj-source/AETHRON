from core.voice.speech_to_text import listen_once
from core.voice.wake_listener import wait_for_wake_word
from core.intelligence.brain import ask_aethron, record_interaction
from core.intelligence.action_context import remember_successful_open, resolve_follow_up
from core.memory.memory_commands import handle_memory_command
from core.missions.mission_commands import handle_mission_command
from core.system_control import handle_system_command
from core.system_control_v2 import handle_system_command_v2
from core.voice.voice_engine import speak, get_current_voice


STANDBY_COMMANDS = (
    "shut down",
    "shutdown",
    "shut down aethron",
    "shutdown aethron",
    "stop listening",
    "go to standby",
    "stop aethron",
)

EXIT_COMMANDS = (
    "exit aethron",
    "quit aethron",
)


def run_voice_assistant():
    print("\n================================")
    print("             AETHRON")
    print("================================")
    print("AI: Llama 3.2 3B")
    print(f"Voice: {get_current_voice()}")
    print("Wake phrase: Hey, wake up")
    print("Idle timeout: 30 seconds")
    print("Say 'shut down' for standby or 'exit AETHRON' to close.\n")

    while True:
        try:
            wait_for_wake_word()
            speak("Systems online. I am listening.")

            print("\nAETHRON: Listening for your command.")

            while True:
                # Return to standby after 30 seconds without a command.
                user_input = listen_once(timeout=30)

                if not user_input:
                    print("AETHRON: 30 seconds without a command. Returning to standby.")
                    break

                command = " ".join(user_input.lower().strip().split())

                if command in STANDBY_COMMANDS:
                    speak("Returning to standby. Say hey, wake up when you need me.")
                    print("AETHRON: Returning to standby.")
                    break

                if command in EXIT_COMMANDS:
                    speak("Shutting down. Until next time.")
                    print("AETHRON: Assistant terminated.")
                    return

                resolved_command, context_message = resolve_follow_up(user_input)

                if context_message:
                    response = context_message
                    record_interaction(user_input, response)
                else:
                    command_to_route = resolved_command or user_input
                    response = handle_system_command(command_to_route)

                    if response is not None:
                        remember_successful_open(command_to_route, response)

                    if response is None:
                        response = handle_system_command_v2(command_to_route)
                    if response is None:
                        response = handle_memory_command(command_to_route)
                    if response is None:
                        response = handle_mission_command(command_to_route)

                    if response is None:
                        response = ask_aethron(user_input)
                    else:
                        record_interaction(user_input, response)

                if not response or not response.strip():
                    print("AETHRON: No response generated.")
                    continue

                print(f"\nAETHRON: {response}\n")

                interrupted = speak(response)

                if interrupted:
                    print("AETHRON: Ready for your new instruction.")
                    continue

        except KeyboardInterrupt:
            print("\nAETHRON: Shutting down.")
            break

        except Exception as error:
            print(f"\nAETHRON system error: {error}")
            print("Returning to standby...")


if __name__ == "__main__":
    run_voice_assistant()
