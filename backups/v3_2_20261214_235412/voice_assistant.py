
from core.voice.speech_to_text import listen_once
from core.voice.wake_listener import wait_for_wake_word
from core.intelligence.brain import ask_aethron, record_interaction
from core.memory.memory_commands import handle_memory_command
from core.missions.mission_commands import handle_mission_command
from core.system_control import handle_system_command
from core.system_control_v2 import handle_system_command_v2
from core.voice.voice_engine import speak, get_current_voice


SHUTDOWN_COMMANDS = (
    "shutdown aethron",
    "exit aethron",
    "stop aethron",
)


def run_voice_assistant():

    print("\n================================")
    print("             AETHRON")
    print("================================")
    print("AI: Llama 3.2 3B")
    print(f"Voice: {get_current_voice()}")
    print("Wake phrase: Hey, wake up")
    print("Voice interruption: Enabled")
    print("Say 'Shutdown AETHRON' to exit.\n")

    while True:
        try:
            # STANDBY
            wait_for_wake_word()

            speak("Systems online. I am listening.")

            print("\nAETHRON: Listening for your command.")

            while True:

                # LISTEN
                user_input = listen_once(timeout=15)

                if not user_input:
                    print(
                        "AETHRON: No command detected. "
                        "Returning to standby."
                    )
                    break

                command = user_input.lower().strip()

                if command in SHUTDOWN_COMMANDS:
                    speak("Shutting down. Until next time.")
                    print("AETHRON: Voice session terminated.")
                    return

                # THINK
                print("\nAETHRON: Processing...")
                response = handle_system_command(user_input)
                if response is None:
                    response = handle_system_command_v2(user_input)
                if response is None:
                    response = handle_memory_command(user_input)
                if response is None:
                    response = handle_mission_command(user_input)

                if response is None:
                    response = ask_aethron(user_input)
                else:
                    # AI conversations are already saved inside ask_aethron.
                    # Only log operations handled by command modules here.
                    record_interaction(user_input, response)

                if not response or not response.strip():
                    print("AETHRON: No response generated.")
                    continue

                print(f"\nAETHRON: {response}\n")

                # SPEAK + MONITOR FOR INTERRUPTION
                interrupted = speak(response)

                if interrupted:
                    print(
                        "\nAETHRON: Ready for your new instruction."
                    )
                    # Return to LISTEN without requiring wake phrase.
                    continue

        except KeyboardInterrupt:
            print("\nAETHRON: Shutting down.")
            break

        except Exception as error:
            print(f"\nAETHRON system error: {error}")
            print("Returning to standby...")


if __name__ == "__main__":
    run_voice_assistant()

