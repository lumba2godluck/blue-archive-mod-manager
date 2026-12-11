# Blue Archive Mod Manager

A simple desktop mod manager for **Blue Archive** (Steam / Windows). Enable or disable `.bundle` mods with one click, with automatic backups of your original game files and a built-in character preview.

> **Unofficial tool.** Not affiliated with or endorsed by Nexon, Yostar or any other publisher of the game. Modding may violate the game's Terms of Service. **Use at your own risk.** This repository contains no game files and no mods.

## Features

- Enable / disable mods individually, per folder (group), or all at once, then **Apply Changes**
- Original game files are backed up automatically before they are replaced
- **Restore Original** puts every original file back
- **Automatic CRC fix**, so the game accepts the modded bundles
- **Built-in character preview**: see a mod's character assembled in the app without opening the game (zoom, pan, save as PNG, optional background)
- **Character names**: the mod list shows names like "Hasumi (Track)" instead of `ch0190`, and the search finds mods by name
- **Android mod detection**: mods built for the Android version cannot be used on Steam. They get a red tag and a warning before you enable them, and they can be converted to PC format
- **Update Old Mods**: converts old single-file mods to the split files that newer game versions use
- **Organize**: keeps the mods folder tidy, one folder per character
- Search bar, console log, system tray, and **Launch Game** through Steam
- Built-in update checker (GitHub Releases)
- Blue Archive style interface

## Installation

1. Download the latest `.zip` from the [Releases](../../releases) page and extract it to its **own folder**, for example `C:\BlueArchiveMM\`.
2. Run `BlueArchiveModManager.exe`. If your game is in a protected folder, right-click it and choose **Run as administrator**.
3. Open **Settings**, then set:
   - **Game Executable** → your `BlueArchive.exe`
   - **Mods Directory** and **Backups Directory** (the defaults are fine)
4. Click **Save**.

## Adding mods

Put your `.bundle` mod files in the Mods Directory. Sub-folders become groups:

```
mods\
├── Hasumi (Track)\
│   ├── assets-_mx-spinelobbies-ch0190_home-_mxdependency-..._assets_all_<crc>.bundle
│   └── assets-_mx-spinecharacters-ch0190_spr-_mxdependency-..._assets_all_<crc>.bundle
└── Another Character\
    └── ...
```

A mod is matched to the game file with the same name (the date and CRC at the end of the name do not have to match). Switch it on in the **Mods** page, then click **Apply Changes**.

Mods are applied **permanently** to the game files until you disable them or click **Restore Original**.

## Preview

Click **Preview** on a mod to see its character. The app extracts the textures and Spine data from the bundle and assembles the character in its resting pose, without animation. By default only the character is shown; tick **Show background** for the whole scene.

- Works with Spine 4.x binary skeletons (`.skel`)
- Needs [UnityPy](https://github.com/K0lb3/UnityPy), which is included in `requirements.txt`
- An external Spine Skeleton Viewer (`.jar`, needs Java 9+) can still be set in **Settings** to see the animation. It is optional.

## Android mods

Bundles made for the Android version of the game do not work on the Steam version. They use a different build target and mobile texture formats, and the game may show an error or fail to load the character. The manager detects them and shows a red **Android - convert for Steam** tag. Convert them to PC format before enabling them. The original Android file is kept in the `android_originals` folder.

## Character names

Names come from a public list. Click **Settings → Update names** to download the latest list (internet needed). Without it, mods are still shown by their file code.

## Tips & safety

- Close the game before applying or restoring mods.
- Run **Restore Original** **before** updating the game or using Steam's "Verify integrity of game files", then enable your mods again afterwards.
- Keep your `backups` folder. It holds the only copy of the original files that were replaced.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `Access denied` in the log | Close the game, run the manager as Administrator, or check that the files are not read-only. If you just used **Preview**, restart the manager and try again |
| A mod has no effect | Check the Game Executable path in Settings and that the mod's file name matches a game file |
| Game error such as "Not Exist CharacterId" | The mod was probably built for another platform or game version. Check for the Android tag, or disable that mod |
| Preview says an atlas page is missing | The mod bundle has no texture for that page. Try another version of the mod |
| Antivirus flags the `.exe` | Common false positive with PyInstaller. Build from source if you prefer |

## Run from source

Python 3.10 or newer is recommended.

```
pip install -r requirements.txt
python main.py
```

Build the executable with `build.bat` (put your `icon.ico` next to `main.py` first).

## Credits

- Character names: [Kivo Wiki](https://kivo.wiki) data via [Agent-0808/BA-characters-internal-id](https://github.com/Agent-0808/BA-characters-internal-id), licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- [UnityPy](https://github.com/K0lb3/UnityPy) for reading Unity bundles
- [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) for the interface

## License

MIT, see [LICENSE](LICENSE).
