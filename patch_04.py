from pathlib import Path
import shutil

p = Path("kxko.py")
source = p.read_text(encoding="utf-8-sig")

backup = Path("kxko.py.backup_04")
shutil.copy2(p, backup)
print("Backup created:", backup)

start = source.index("    def generate_json(self, system, user):")
end = source.index("\nAI = AIProvider(CONFIG)", start)

new_method = '''    def generate_json(self, system, user):
        if self.provider != "ollama":
            raise ValueError("Unsupported AI provider: " + self.provider)

        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": json.dumps(user, ensure_ascii=False)
            }
        ]

        for attempt in range(3):
            payload = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "format": "json",
                "options": {
                    "temperature": 0.3,
                    "num_predict": self.max_tokens
                },
                "keep_alive": "5m"
            }

            request = urllib.request.Request(
                self.endpoint + "/api/chat",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}
            )

            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    result = json.loads(response.read())

                content = result["message"]["content"]
                parsed = json.loads(content)

                if not isinstance(parsed, dict):
                    raise ValueError("Model response must be a JSON object.")

                return parsed

            except (json.JSONDecodeError, KeyError, ValueError) as error:
                print(
                    "\\\\nINVALID MODEL RESPONSE "
                    + str(attempt + 1) + "/3:",
                    str(error)[:250]
                )

                if attempt < 2:
                    messages.append({
                        "role": "user",
                        "content": (
                            "Your previous response was invalid. "
                            "Return a NEW, complete, valid JSON object. "
                            "Use short strings, avoid unnecessary detail, "
                            "and include every required field. "
                            "Do not truncate the response."
                        )
                    })

                else:
                    remember(
                        "model_error",
                        "Three invalid JSON responses: " + str(error)
                    )

            except Exception as error:
                remember("model_error", str(error))
                print("\\\\nMODEL CONNECTION ERROR:", error)
                break

        print("No valid response received. Ending this decision safely.")

        return {
            "goal": "Recover from an invalid model response",
            "summary": "The model did not produce valid JSON.",
            "action": {},
            "reflection": "Retry in a later cycle."
        }
'''

source = source[:start] + new_method + source[end:]

p.write_text(source, encoding="utf-8")
print("JSON recovery installed.")
