# Hey Skydive

Say **Hey Skydive** to start Skydive from Windows. This independent, experimental Python helper learns your wake phrase from three examples and listens in the background.

When it hears a match, it checks for the Skydive taskbar window. If needed, it launches the app and waits up to 20 seconds for that window. It then sends **Ctrl+Shift+Space** once. An eight-second cooldown limits repeat triggers.

## Before you install

Use Windows 11 with Python 3.13 (64-bit) including Tkinter, a microphone, and the ChatGPT desktop app with Skydive set up. **Test Ctrl+Shift+Space manually first.** The helper relies on that shortcut starting voice mode on your machine. If it only opens the bar, the helper cannot turn on the microphone separately.

## Quick start

Extract the release ZIP, open PowerShell in the folder containing this README, and run the following commands.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\HeySkydive.pyw
```

Keep the folder and its virtual environment in place. The installed shortcuts use that Python interpreter.

1. Select the microphone and check that the level meter moves.
2. Select **Learn my voice** and say “Hey Skydive” three times, leaving a second of quiet between examples.
3. Select **Test wake phrase** and repeat it once. This checks recognition without opening Skydive.
4. Close the Skydive bar and select **Test shortcut**. If the listening waveform appears, select **Voice started** and end the test session.
5. Choose whether to start at sign-in, then select **Save and run**. Say the wake phrase, pause for the waveform, and give your command.

## Controls

| Action | How |
| --- | --- |
| Open settings | Ctrl+Alt+Shift+K or the Skydive Voice desktop shortcut |
| Test the Skydive shortcut | Ctrl+Alt+Shift+T |
| Pause or resume the helper | Right-click its tray icon or use Settings |
| Stop the helper | Choose Exit |

Pausing persists across restarts. End any active Skydive voice session separately. To disable startup, clear **Start at Windows sign-in** and save again.

## Privacy and limitations

The helper computes acoustic features locally and compares them using dynamic time warping. It uses no API key and writes no audio recordings. It stores the selected device and derived voice patterns in `%LOCALAPPDATA%\HeySkydive\settings.npz`. Treat this file as private. Skydive itself can access your microphone and screen when activated.

Similar sounds can cause accidental activation. This is not speaker authentication. Pause the helper when you do not want voice activation. Skydive updates, a remapped shortcut, or a different microphone can affect reliability. If the shortcut test fails, check the shortcut manually and close older listeners before retrying.

## Tests and removal

Run `.\.venv\Scripts\python.exe -m unittest -v` from this folder. Tests simulate startup and keyboard input. Use the two setup tests to verify your actual hardware and app.

To uninstall, disable startup, exit the helper, and remove its Skydive Voice shortcuts and `%LOCALAPPDATA%\HeySkydive` folder. Removing that folder also removes your training data.

This project is independent of OpenAI and does not include the Skydive app.
