
from core.intelligence.brain import ask_aethron
from core.voice.voice_engine import speak, get_current_voice


def run_assistant():
    print("\n================================")
    print("       AETHRON ONLINE")
    print("================================")
    print("AI: Llama 3.2 3B")
    print(f"Voice: {get_current_voice()}")
    print("Type 'exit' to shut down.\n")

    speak("AETHRON online. I am ready to assist you.")

    while True:
        try:
            user_input = input("YOU: ").strip()

            if user_input.lower() in ("exit", "quit"):
                speak("Shutting down. Until next time.")
                print("AETHRON: Session terminated.")
                break

            if not user_input:
                continue

            response = ask_aethron(user_input)

            print(f"\nAETHRON: {response}\n")

            if response.strip():
                speak(response)

        except KeyboardInterrupt:
            print("\nAETHRON: Session interrupted.")
            break

        except Exception as error:
            print(f"\nSystem error: {error}")


if __name__ == "__main__":
    run_assistant()
