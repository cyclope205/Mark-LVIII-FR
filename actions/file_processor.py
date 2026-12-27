"""
file_processor.py — JARVIS Universal File Processor

Supported types:
  image   → describe, ocr, resize, convert, compress, crop
  pdf     → summarize, extract_text, extract_pages, to_word
  docx    → summarize, extract_text, reformat, translate_hint
  txt/md  → summarize, reformat, translate_hint, word_count
  csv     → analyze, filter, sort, convert, stats
  xlsx    → analyze, filter, convert, stats
  json    → validate, format, extract, convert
  code    → explain, review, fix, run, document
  audio   → transcribe, trim, convert, info
  video   → trim, extract_audio, extract_frame, info, compress
  zip     → list, extract
  pptx    → summarize, extract_text, to_pdf
"""

import os
import re
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime

# Model choice, timeout and fallback ladder all live in core/gemini.py.
from core import gemini

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _gemini_client(tier: str = gemini.SMART):
    """Summarising documents and reading images — the reasoning tier, with a
    long deadline because the input can be a whole file."""
    class _W:
        def generate_content(self, contents):
            resp = gemini.call(contents, tier=tier, timeout_ms=90000)
            if resp is None:
                raise RuntimeError("tous les modèles Gemini de l'échelle ont échoué")
            return resp

    return _W()


def _detect_type(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    image_exts = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "svg", "ico"}
    video_exts = {"mp4", "avi", "mov", "mkv", "wmv", "flv", "webm", "m4v", "3gp"}
    audio_exts = {"mp3", "wav", "ogg", "m4a", "aac", "flac", "wma", "opus"}
    code_exts  = {"py", "js", "ts", "jsx", "tsx", "html", "css", "java", "c",
                  "cpp", "cs", "go", "rs", "rb", "php", "swift", "kt", "sh",
                  "bash", "ps1", "lua", "r", "m", "sql", "yaml", "toml"}
    archive_exts = {"zip", "rar", "tar", "gz", "7z", "bz2", "xz"}

    if ext in image_exts:  return "image"
    if ext in video_exts:  return "video"
    if ext in audio_exts:  return "audio"
    if ext in code_exts:   return "code"
    if ext in archive_exts: return "archive"
    if ext == "pdf":       return "pdf"
    if ext in ("docx", "doc"): return "docx"
    if ext in ("txt", "md", "rst", "log"): return "text"
    if ext in ("csv", "tsv"): return "csv"
    if ext in ("xlsx", "xls", "ods"): return "excel"
    if ext == "json":      return "json"
    if ext == "xml":       return "xml"
    if ext in ("pptx", "ppt"): return "pptx"
    return "unknown"


def _file_size_str(path: Path) -> str:
    size = path.stat().st_size
    if size < 1024:        return f"{size} o"
    if size < 1024**2:     return f"{size/1024:.1f} Ko"
    if size < 1024**3:     return f"{size/1024**2:.1f} Mo"
    return f"{size/1024**3:.1f} Go"

def _output_path(src: Path, suffix: str, new_ext: str = None) -> Path:
    ext  = new_ext or src.suffix
    name = f"{src.stem}_{suffix}{ext}"
    return src.parent / name

def _process_image(path: Path, action: str, params: dict, speak=None) -> str:
    try:
        from PIL import Image
    except ImportError:
        return "Pillow n'est pas installé. Lance : pip install Pillow"

    action = action or "describe"

    if action in ("describe", "ocr", "analyze", "read", "extract_text"):
        try:
            model  = _gemini_client()
            img    = Image.open(path)
            prompt = {
                "describe": "Décris cette image en détail, en français.",
                "ocr":      "Extrais tout le texte visible dans cette image. Renvoie uniquement le texte, formaté clairement.",
                "analyze":  "Analyse cette image en profondeur, en français : objets, couleurs, composition, tout texte, contexte.",
                "read":     "Lis tout le texte de cette image, en préservant la structure et le formatage.",
                "extract_text": "Extrais tout le texte de cette image.",
            }.get(action, "Décris cette image, en français.")

            if params.get("instruction"):
                prompt = params["instruction"]

            response = model.generate_content([prompt, img])
            result   = response.text.strip()

            if len(result) > 500 and params.get("save", True):
                out = _output_path(path, "result", ".txt")
                out.write_text(result, encoding="utf-8")
                return f"{result[:300]}...\n\nRésultat complet enregistré dans : {out}"
            return result
        except Exception as e:
            return f"L'analyse d'image par IA a échoué : {e}"

    if action == "resize":
        width  = int(params.get("width",  0))
        height = int(params.get("height", 0))
        scale  = float(params.get("scale", 0))
        try:
            img = Image.open(path)
            w, h = img.size
            if scale:
                new_size = (int(w * scale), int(h * scale))
            elif width and height:
                new_size = (width, height)
            elif width:
                new_size = (width, int(h * width / w))
            elif height:
                new_size = (int(w * height / h), height)
            else:
                return "Précise une largeur, une hauteur ou une échelle."
            out = _output_path(path, f"resized_{new_size[0]}x{new_size[1]}")
            img.resize(new_size, Image.LANCZOS).save(out)
            return f"Redimensionné de {w}x{h} à {new_size[0]}x{new_size[1]}. Enregistré : {out.name}"
        except Exception as e:
            return f"Le redimensionnement a échoué : {e}"

    if action == "convert":
        fmt = params.get("format", "png").lower().strip(".")
        fmt_map = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG",
                   "webp": "WEBP", "bmp": "BMP", "tiff": "TIFF"}
        pil_fmt = fmt_map.get(fmt, fmt.upper())
        try:
            img = Image.open(path).convert("RGB") if fmt == "jpg" else Image.open(path)
            out = _output_path(path, "converted", f".{fmt}")
            img.save(out, pil_fmt)
            return f"Converti en {fmt.upper()}. Enregistré : {out.name}"
        except Exception as e:
            return f"La conversion a échoué : {e}"

    if action == "compress":
        quality = int(params.get("quality", 70))
        try:
            img = Image.open(path).convert("RGB")
            out = _output_path(path, f"compressed_q{quality}", ".jpg")
            img.save(out, "JPEG", quality=quality, optimize=True)
            before = _file_size_str(path)
            after  = _file_size_str(out)
            return f"Compressé : {before} → {after}. Enregistré : {out.name}"
        except Exception as e:
            return f"La compression a échoué : {e}"

    if action == "info":
        try:
            img = Image.open(path)
            return (f"Infos image : {img.format}, {img.size[0]}x{img.size[1]} px, "
                    f"mode : {img.mode}, taille : {_file_size_str(path)}")
        except Exception as e:
            return f"Les infos ont échoué : {e}"

    return _process_image(path, "describe", {"instruction": f"{action}: {params}"})

def _process_pdf(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "summarize"

    def _extract_pdf_text(max_chars=50000) -> str:
        text = ""
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    text += (page.extract_text() or "") + "\n"
        except ImportError:
            try:
                import PyPDF2
                with open(path, "rb") as f:
                    reader = PyPDF2.PdfReader(f)
                    for page in reader.pages:
                        text += page.extract_text() + "\n"
            except ImportError:
                return ""
        return text[:max_chars]

    if action in ("summarize", "extract_text", "translate_hint", "analyze", "reformat"):
        text = _extract_pdf_text()
        if not text.strip():
            return "Impossible d'extraire le texte du PDF (peut-être scanné/basé sur des images)."

        if action == "extract_text":
            out = _output_path(path, "text", ".txt")
            out.write_text(text, encoding="utf-8")
            return f"Texte extrait ({len(text)} caractères). Enregistré : {out.name}"

        prompt_map = {
            "summarize":      f"Résume ce document PDF de façon concise, en français :\n\n{text}",
            "analyze":        f"Analyse ce document en profondeur, en français :\n\n{text}",
            "translate_hint": f"Dans quelle langue est ce document et que dit-il ? Résume en français :\n\n{text}",
            "reformat":       f"Reformate ce texte proprement avec une structure correcte :\n\n{text}",
        }
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt_map.get(action, f"Analyse en français :\n\n{text}"))
            result   = response.text.strip()
            if len(result) > 600 and params.get("save", True):
                out = _output_path(path, action, ".txt")
                out.write_text(result, encoding="utf-8")
                return f"{result[:400]}...\n\nRésultat complet enregistré : {out.name}"
            return result
        except Exception as e:
            return f"L'analyse par IA a échoué : {e}"

    if action == "info":
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                pages = len(pdf.pages)
            return f"PDF : {pages} pages, taille : {_file_size_str(path)}"
        except Exception:
            return f"Taille du PDF : {_file_size_str(path)}"

    if action == "to_word":
        text = _extract_pdf_text()
        if not text:
            return "Impossible d'extraire le texte à convertir."
        try:
            from docx import Document
            doc  = Document()
            doc.add_heading(path.stem, 0)
            for para in text.split("\n\n"):
                if para.strip():
                    doc.add_paragraph(para.strip())
            out = _output_path(path, "converted", ".docx")
            doc.save(out)
            return f"Converti en document Word. Enregistré : {out.name}"
        except ImportError:
            return "python-docx n'est pas installé. Lance : pip install python-docx"

    return f"Action PDF inconnue : '{action}'. Essaie : summarize, extract_text, info, to_word"

def _process_text_doc(path: Path, file_type: str, action: str,
                       params: dict, speak=None) -> str:
    action = action or "summarize"

    def _read_content() -> str:
        if file_type == "docx":
            try:
                from docx import Document
                doc  = Document(path)
                return "\n".join(p.text for p in doc.paragraphs)
            except ImportError:
                return "python-docx n'est pas installé."
            except Exception as e:
                return f"La lecture a échoué : {e}"
        else:
            return path.read_text(encoding="utf-8", errors="ignore")

    content = _read_content()
    if not content.strip():
        return "Le fichier semble vide."

    if action == "word_count":
        words = len(content.split())
        chars = len(content)
        lines = content.count("\n")
        return f"Nombre de mots : {words} mots, {chars} caractères, {lines} lignes."

    if action == "extract_text":
        if file_type != "txt":
            out = _output_path(path, "extracted", ".txt")
            out.write_text(content, encoding="utf-8")
            return f"Texte extrait. Enregistré : {out.name}"
        return content[:2000]

    instruction = params.get("instruction", "")
    prompt_map  = {
        "summarize":  f"Résume ce document de façon concise, en français :\n\n{content[:40000]}",
        "analyze":    f"Analyse ce document, en français :\n\n{content[:40000]}",
        "reformat":   f"Reformate ce texte avec une structure propre, des titres et paragraphes corrects :\n\n{content[:40000]}",
        "fix":        f"Corrige les problèmes de grammaire, d'orthographe et de style dans ce texte :\n\n{content[:40000]}",
        "translate_hint": f"Dans quelle langue est-ce et que dit-il ? Résume en français :\n\n{content[:10000]}",
        "to_bullet":  f"Convertis ce texte en un résumé clair à puces, en français :\n\n{content[:40000]}",
        "custom":     f"{instruction}\n\n{content[:40000]}",
    }

    if action not in prompt_map:

        action  = "custom"
        instruction = action

    try:
        model    = _gemini_client()
        response = model.generate_content(prompt_map[action])
        result   = response.text.strip()
        if len(result) > 600 and params.get("save", True):
            out = _output_path(path, action, ".txt")
            out.write_text(result, encoding="utf-8")
            return f"{result[:400]}...\n\nRésultat complet enregistré : {out.name}"
        return result
    except Exception as e:
        return f"Le traitement par IA a échoué : {e}"


def _process_data(path: Path, file_type: str, action: str,
                  params: dict, speak=None) -> str:
    try:
        import pandas as pd
    except ImportError:
        return "pandas n'est pas installé. Lance : pip install pandas openpyxl"

    action = action or "analyze"

    try:
        if file_type == "csv":
            df = pd.read_csv(path, encoding="utf-8", errors="replace")
        else:
            df = pd.read_excel(path)
    except Exception as e:
        return f"Impossible de lire le fichier : {e}"

    if action == "info":
        return (f"Lignes : {len(df)}, Colonnes : {len(df.columns)}\n"
                f"Colonnes : {', '.join(df.columns.tolist())}\n"
                f"Taille : {_file_size_str(path)}")

    if action == "stats":
        try:
            desc = df.describe(include="all").to_string()
            return f"Statistiques :\n{desc[:2000]}"
        except Exception as e:
            return f"Les statistiques ont échoué : {e}"

    if action == "analyze":
        preview = df.head(50).to_string()
        prompt  = (f"Analyse ce jeu de données, en français. Colonnes : {list(df.columns)}\n"
                   f"Lignes : {len(df)}\nAperçu :\n{preview}\n\n"
                   f"Donne des aperçus, des motifs et des constats notables.")
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"L'analyse par IA a échoué : {e}"

    if action in ("convert", "to_csv", "to_excel", "to_json"):
        fmt = {"to_csv": "csv", "to_excel": "xlsx", "to_json": "json",
               "convert": params.get("format", "csv")}.get(action, "csv")
        try:
            if fmt == "csv":
                out = _output_path(path, "converted", ".csv")
                df.to_csv(out, index=False, encoding="utf-8")
            elif fmt == "xlsx":
                out = _output_path(path, "converted", ".xlsx")
                df.to_excel(out, index=False)
            elif fmt == "json":
                out = _output_path(path, "converted", ".json")
                df.to_json(out, orient="records", force_ascii=False, indent=2)
            return f"Converti en {fmt.upper()}. Enregistré : {out.name}"
        except Exception as e:
            return f"La conversion a échoué : {e}"

    if action == "filter":
        col       = params.get("column", "")
        value     = params.get("value", "")
        condition = params.get("condition", "equals")
        if not col or col not in df.columns:
            return f"Colonne '{col}' introuvable. Disponibles : {', '.join(df.columns)}"
        try:
            if condition == "equals":     filtered = df[df[col] == value]
            elif condition == "contains": filtered = df[df[col].astype(str).str.contains(str(value), case=False)]
            elif condition == "gt":       filtered = df[df[col] > float(value)]
            elif condition == "lt":       filtered = df[df[col] < float(value)]
            else:                         filtered = df[df[col] == value]
            out = _output_path(path, "filtered", ".csv")
            filtered.to_csv(out, index=False)
            return f"Filtré : {len(filtered)} lignes correspondent. Enregistré : {out.name}"
        except Exception as e:
            return f"Le filtrage a échoué : {e}"

    if action == "sort":
        col = params.get("column", df.columns[0])
        asc = params.get("ascending", True)
        try:
            sorted_df = df.sort_values(col, ascending=asc)
            out = _output_path(path, "sorted", path.suffix)
            sorted_df.to_csv(out, index=False)
            return f"Trié par '{col}'. Enregistré : {out.name}"
        except Exception as e:
            return f"Le tri a échoué : {e}"

    preview = df.head(30).to_string()
    try:
        model    = _gemini_client()
        response = model.generate_content(
            f"Tâche : {action}\nJeu de données ({len(df)} lignes, colonnes : {list(df.columns)}) :\n{preview}"
        )
        return response.text.strip()
    except Exception as e:
        return f"Le traitement a échoué : {e}"


def _process_json(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "analyze"
    try:
        content = path.read_text(encoding="utf-8")
        data    = json.loads(content)
    except Exception as e:
        return f"JSON invalide : {e}"

    if action == "validate":
        return f"JSON valide. Type : {type(data).__name__}, taille : {_file_size_str(path)}"

    if action == "format":
        out = _output_path(path, "formatted", ".json")
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return f"JSON formaté enregistré : {out.name}"

    if action in ("analyze", "summarize", "extract"):
        preview = json.dumps(data, indent=2, ensure_ascii=False)[:8000]
        prompt  = f"Tâche : {action} ces données JSON (réponds en français) :\n{preview}"
        if params.get("instruction"):
            prompt = f"{params['instruction']}\n\nDonnées JSON :\n{preview}"
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"Le traitement par IA a échoué : {e}"

    if action == "to_csv":
        try:
            import pandas as pd
            if isinstance(data, list):
                df  = pd.DataFrame(data)
                out = _output_path(path, "converted", ".csv")
                df.to_csv(out, index=False)
                return f"Converti en CSV. Enregistré : {out.name}"
            return "Le JSON doit être un tableau d'objets pour être converti en CSV."
        except ImportError:
            return "pandas n'est pas installé."

    return _process_json(path, "analyze", {"instruction": action})

def _process_code(path: Path, action: str, params: dict, speak=None) -> str:
    action  = action or "explain"
    content = path.read_text(encoding="utf-8", errors="ignore")
    ext     = path.suffix.lstrip(".")

    if action == "run":
        if ext == "py":
            try:
                result = subprocess.run(
                    ["python", str(path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
                )
                out = result.stdout or result.stderr
                return f"Sortie :\n{out[:2000]}" if out else "Aucune sortie."
            except subprocess.TimeoutExpired:
                return "Délai d'exécution dépassé (30 s)."
            except Exception as e:
                return f"L'exécution a échoué : {e}"
        return f"L'exécution directe n'est pas prise en charge pour les fichiers .{ext}."

    if action == "info":
        lines = content.count("\n")
        words = len(content.split())
        return f"Fichier de code : {lines} lignes, {words} mots, {_file_size_str(path)}"

    prompt_map = {
        "explain":   f"Explique ce code {ext} clairement, en français :\n\n```{ext}\n{content[:30000]}\n```",
        "review":    f"Relis ce code {ext} pour les bugs, problèmes et améliorations, en français :\n\n```{ext}\n{content[:30000]}\n```",
        "fix":       f"Corrige les bugs de ce code {ext} et renvoie la version corrigée :\n\n```{ext}\n{content[:30000]}\n```",
        "optimize":  f"Optimise ce code {ext} pour la performance et la lisibilité :\n\n```{ext}\n{content[:30000]}\n```",
        "document":  f"Ajoute une documentation/des commentaires corrects (en français) à ce code {ext} :\n\n```{ext}\n{content[:30000]}\n```",
        "summarize": f"Résume ce que fait ce code {ext}, en français :\n\n```{ext}\n{content[:30000]}\n```",
        "test":      f"Écris des tests unitaires pour ce code {ext} :\n\n```{ext}\n{content[:30000]}\n```",
    }

    instruction = params.get("instruction", "")
    if action not in prompt_map:
        prompt = f"{action}\n\n```{ext}\n{content[:30000]}\n```"
        if instruction:
            prompt = f"{instruction}\n\n```{ext}\n{content[:30000]}\n```"
    else:
        prompt = prompt_map[action]

    try:
        model    = _gemini_client()
        response = model.generate_content(prompt)
        result   = response.text.strip()

        if action in ("fix", "optimize", "document") and params.get("save", True):
            out = _output_path(path, action)
            code_match = re.search(r"```(?:\w+)?\n(.*?)```", result, re.DOTALL)
            code_to_save = code_match.group(1) if code_match else result
            out.write_text(code_to_save, encoding="utf-8")
            return f"{result[:400]}...\n\nEnregistré : {out.name}"
        return result
    except Exception as e:
        return f"Le traitement par IA a échoué : {e}"

def _process_audio(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "transcribe"

    if action == "info":
        try:
            from pydub import AudioSegment
            audio    = AudioSegment.from_file(path)
            duration = len(audio) / 1000
            mins, secs = divmod(int(duration), 60)
            return (f"Audio : {mins} min {secs} s, "
                    f"{audio.channels} canaux, "
                    f"{audio.frame_rate}Hz, "
                    f"{_file_size_str(path)}")
        except ImportError:
            return f"Fichier audio : {_file_size_str(path)} (installe pydub pour plus d'infos)"
        except Exception as e:
            return f"Les infos ont échoué : {e}"

    if action == "transcribe":
        try:
            model   = _gemini_client()
            content = path.read_bytes()
            mime    = {
                "mp3": "audio/mp3", "wav": "audio/wav",
                "ogg": "audio/ogg", "m4a": "audio/mp4",
                "aac": "audio/aac", "flac": "audio/flac",
            }.get(path.suffix.lstrip(".").lower(), "audio/mpeg")
            response = model.generate_content([
                "Transcris fidèlement toute la parole de ce fichier audio.",
                {"mime_type": mime, "data": content}
            ])
            result = response.text.strip()
            if params.get("save", True):
                out = _output_path(path, "transcript", ".txt")
                out.write_text(result, encoding="utf-8")
                return f"Transcription enregistrée : {out.name}\n\nAperçu : {result[:300]}"
            return result
        except Exception as e:
            return f"La transcription a échoué : {e}"

    if action == "convert":
        fmt = params.get("format", "mp3").lstrip(".")
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_file(path)
            out   = _output_path(path, "converted", f".{fmt}")
            audio.export(out, format=fmt)
            return f"Converti en {fmt.upper()}. Enregistré : {out.name}"
        except ImportError:
            return "pydub n'est pas installé. Lance : pip install pydub"
        except Exception as e:
            return f"La conversion a échoué : {e}"

    if action == "trim":
        start = float(params.get("start", 0))
        end   = float(params.get("end",   0))
        try:
            from pydub import AudioSegment
            audio   = AudioSegment.from_file(path)
            end_ms  = int(end * 1000)   if end   else len(audio)
            trimmed = audio[int(start * 1000):end_ms]
            out     = _output_path(path, f"trim_{int(start)}s_{int(end)}s")
            trimmed.export(out, format=path.suffix.lstrip("."))
            return f"Audio découpé ({int(start)} s–{int(end)} s). Enregistré : {out.name}"
        except ImportError:
            return "pydub n'est pas installé."
        except Exception as e:
            return f"Le découpage a échoué : {e}"

    return f"Action audio inconnue : '{action}'. Essaie : transcribe, info, convert, trim"

def _process_video(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "info"


    def _ffmpeg_available() -> bool:
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=3)
            return True
        except Exception:
            return False

    if action == "info":
        try:
            result = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10
            )
            data     = json.loads(result.stdout)
            fmt      = data.get("format", {})
            duration = float(fmt.get("duration", 0))
            mins, secs = divmod(int(duration), 60)
            size     = _file_size_str(path)
            streams  = data.get("streams", [])
            video_s  = next((s for s in streams if s["codec_type"] == "video"), {})
            w        = video_s.get("width", "?")
            h        = video_s.get("height", "?")
            fps      = video_s.get("r_frame_rate", "?")
            return f"Vidéo : {mins} min {secs} s, {w}x{h}, {fps} ips, {size}"
        except Exception:
            return f"Fichier vidéo : {_file_size_str(path)}"

    if action == "extract_audio":
        if not _ffmpeg_available():
            return "ffmpeg introuvable. Installe ffmpeg pour extraire l'audio."
        out = _output_path(path, "audio", ".mp3")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), "-q:a", "0", "-map", "a", str(out), "-y"],
                capture_output=True, timeout=300
            )
            return f"Audio extrait. Enregistré : {out.name}"
        except Exception as e:
            return f"L'extraction audio a échoué : {e}"

    if action == "trim":
        start = params.get("start", "00:00:00")
        end   = params.get("end",   "")
        if not _ffmpeg_available():
            return "ffmpeg introuvable."
        out = _output_path(path, f"trim", path.suffix)
        try:
            cmd = ["ffmpeg", "-i", str(path), "-ss", str(start)]
            if end:
                cmd += ["-to", str(end)]
            cmd += ["-c", "copy", str(out), "-y"]
            subprocess.run(cmd, capture_output=True, timeout=600)
            return f"Vidéo découpée enregistrée : {out.name}"
        except Exception as e:
            return f"Le découpage a échoué : {e}"

    if action == "extract_frame":
        timestamp = params.get("timestamp", "00:00:01")
        if not _ffmpeg_available():
            return "ffmpeg introuvable."
        out = _output_path(path, f"frame_{timestamp.replace(':', '')}", ".jpg")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), "-ss", timestamp,
                 "-vframes", "1", str(out), "-y"],
                capture_output=True, timeout=30
            )
            return f"Image extraite à {timestamp}. Enregistré : {out.name}"
        except Exception as e:
            return f"L'extraction d'image a échoué : {e}"

    if action == "compress":
        crf = int(params.get("quality", 28))  
        if not _ffmpeg_available():
            return "ffmpeg introuvable."
        out = _output_path(path, f"compressed_crf{crf}", ".mp4")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path),
                 "-c:v", "libx264", "-crf", str(crf),
                 "-preset", "medium", "-c:a", "copy",
                 str(out), "-y"],
                capture_output=True, timeout=1800
            )
            before = _file_size_str(path)
            after  = _file_size_str(out)
            return f"Compressé : {before} → {after}. Enregistré : {out.name}"
        except Exception as e:
            return f"La compression a échoué : {e}"

    if action == "transcribe":
        if not _ffmpeg_available():
            return "ffmpeg introuvable. Nécessaire pour la transcription vidéo."
        tmp_audio = Path(tempfile.mktemp(suffix=".mp3"))
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), "-q:a", "0", "-map", "a",
                 str(tmp_audio), "-y"],
                capture_output=True, timeout=300
            )
            result = _process_audio(tmp_audio, "transcribe", params, speak)
            return result
        except Exception as e:
            return f"La transcription vidéo a échoué : {e}"
        finally:
            if tmp_audio.exists():
                tmp_audio.unlink()

    if action == "convert":
        fmt = params.get("format", "mp4").lstrip(".")
        if not _ffmpeg_available():
            return "ffmpeg introuvable."
        out = _output_path(path, "converted", f".{fmt}")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), str(out), "-y"],
                capture_output=True, timeout=1800
            )
            return f"Converti en {fmt.upper()}. Enregistré : {out.name}"
        except Exception as e:
            return f"La conversion a échoué : {e}"

    return f"Action vidéo inconnue : '{action}'. Essaie : info, trim, extract_audio, extract_frame, compress, transcribe, convert"

def _process_archive(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "list"

    if action == "list":
        try:
            import zipfile, tarfile
            ext = path.suffix.lower()
            if ext == ".zip":
                with zipfile.ZipFile(path) as z:
                    names = z.namelist()
            elif ext in (".tar", ".gz", ".bz2", ".xz"):
                with tarfile.open(path) as t:
                    names = t.getnames()
            else:
                return f"Format d'archive non pris en charge : {ext}"
            preview = "\n".join(names[:30])
            suffix  = f"\n... et {len(names)-30} de plus" if len(names) > 30 else ""
            return f"L'archive contient {len(names)} fichiers :\n{preview}{suffix}"
        except Exception as e:
            return f"La liste a échoué : {e}"

    if action == "extract":
        dest = Path(params.get("destination", str(path.parent / path.stem)))
        dest.mkdir(parents=True, exist_ok=True)
        try:
            shutil.unpack_archive(path, dest)
            return f"Extrait dans : {dest}"
        except Exception as e:
            return f"L'extraction a échoué : {e}"

    return f"Action d'archive inconnue : '{action}'. Essaie : list, extract"

def _process_pptx(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "summarize"

    def _read_pptx_text() -> str:
        try:
            from pptx import Presentation
            prs  = Presentation(path)
            text = []
            for i, slide in enumerate(prs.slides, 1):
                slide_text = f"\n--- Diapositive {i} ---\n"
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        slide_text += shape.text.strip() + "\n"
                text.append(slide_text)
            return "\n".join(text)
        except ImportError:
            return "python-pptx n'est pas installé."

    if action in ("summarize", "extract_text", "analyze"):
        text = _read_pptx_text()
        if action == "extract_text":
            out = _output_path(path, "text", ".txt")
            out.write_text(text, encoding="utf-8")
            return f"Texte extrait. Enregistré : {out.name}"
        try:
            model    = _gemini_client()
            prompt   = f"{'Résume' if action == 'summarize' else 'Analyse'} cette présentation, en français :\n{text[:30000]}"
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"Le traitement par IA a échoué : {e}"

    return f"Action PPTX inconnue : '{action}'. Essaie : summarize, extract_text, analyze"

from core import outcome


def file_processor(parameters: dict, player=None, speak=None) -> str:
    file_path_str = parameters.get("file_path", "").strip()
    if not file_path_str:
        return "Aucun chemin de fichier fourni."

    path = Path(file_path_str)
    if not path.exists():
        return f"Fichier introuvable : {file_path_str}"
    if not path.is_file():
        return f"Le chemin n'est pas un fichier : {file_path_str}"

    file_type   = _detect_type(path)
    action      = (parameters.get("action") or "").lower().strip()
    instruction = parameters.get("instruction", "")
    params      = {**parameters, "instruction": instruction}

    log_msg = f"[FileProcessor] {file_type.upper()} | {path.name} | action={action or 'auto'}"
    print(log_msg)
    if player:
        player.write_log(log_msg)

    if file_type == "unknown":
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")[:10000]
            model   = _gemini_client()
            prompt  = f"Fichier : {path.name}\nAperçu du contenu :\n{content}\n\nTâche : {action or instruction or 'Décris ce que contient ce fichier et ce qu\'on peut en faire, en français.'}"
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"Type de fichier inconnu ({path.suffix}). Impossible de traiter : {e}"

    dispatch = {
        "image":   _process_image,
        "pdf":     _process_pdf,
        "docx":    lambda p, a, pm, s: _process_text_doc(p, "docx", a, pm, s),
        "text":    lambda p, a, pm, s: _process_text_doc(p, "text", a, pm, s),
        "csv":     lambda p, a, pm, s: _process_data(p, "csv",   a, pm, s),
        "excel":   lambda p, a, pm, s: _process_data(p, "excel", a, pm, s),
        "json":    _process_json,
        "xml":     lambda p, a, pm, s: _process_json(p, a, pm, s),  
        "code":    _process_code,
        "audio":   _process_audio,
        "video":   _process_video,
        "archive": _process_archive,
        "pptx":    _process_pptx,
    }

    handler = dispatch.get(file_type)
    if not handler:
        return f"Type de fichier non pris en charge : {file_type}"

    try:
        result = handler(path, action, params, speak)
        # A document's contents are not the user speaking. A PDF, a spreadsheet
        # or a text file can carry anything its author put there, including a
        # sentence addressed to whatever reads it — so what comes out of one
        # goes to the model marked as data. See core/outcome.untrusted().
        return outcome.untrusted(f"file:{path.suffix.lstrip('.') or 'text'}",
                                 result) if result else outcome.done(
            "file_processor", file=path.name, note="rien à signaler")
    except Exception as e:
        import traceback
        traceback.print_exc()
        return f"Le traitement a échoué : {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "file_processor",
    "description": "Traite tout fichier que l'utilisateur a téléversé ou déposé sur l'interface. Utilise-le quand l'utilisateur fait référence à un fichier téléversé et veut une action dessus. Prend en charge : images (describe/ocr/resize/compress/convert), PDF (summarize/extract_text/to_word), documents Word et fichiers texte (summarize/fix/reformat/translate), CSV/Excel (analyze/stats/filter/sort/convert), JSON/XML (validate/format/analyze), fichiers de code (explain/review/fix/optimize/run/document/test), audio (transcribe/trim/convert/info), vidéo (trim/extract_audio/extract_frame/compress/transcribe/info), archives (list/extract), présentations (summarize/extract_text). Appelle TOUJOURS cet outil quand un fichier a été téléversé et que l'utilisateur donne une commande à son sujet. Si la commande de l'utilisateur est ambiguë, choisis l'action la plus logique pour ce type de fichier.",
    # Used in place of `description` only when a small model is on a tool
    # budget - Gemini still gets the full text. See providers/schema.py.
    "brief": (
        "Lit un fichier local et répond à des questions à son sujet ou le résume. Mets le chemin dans 'path' et ce qui est voulu dans 'query'."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Chemin complet du fichier téléversé. Laisse vide pour utiliser le fichier actuellement téléversé."
            },
            "action": {
                "type": "STRING",
                "description": "Que faire du fichier. Exemples par type :\nimage: describe | ocr | resize | compress | convert | info\npdf: summarize | extract_text | to_word | info\ndocx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\ncsv/excel: analyze | stats | filter | sort | convert | info\njson: validate | format | analyze | to_csv\ncode: explain | review | fix | optimize | run | document | test\naudio: transcribe | trim | convert | info\nvideo: trim | extract_audio | extract_frame | compress | transcribe | info | convert\narchive: list | extract\npptx: summarize | extract_text | analyze"
            },
            "instruction": {
                "type": "STRING",
                "description": "Instruction libre si action ne couvre pas le besoin. Ex. « traduis ça en turc », « trouve toutes les adresses e-mail »"
            },
            "format": {
                "type": "STRING",
                "description": "Format cible pour la conversion. Ex. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width": {
                "type": "INTEGER",
                "description": "Largeur cible pour le redimensionnement d'image"
            },
            "height": {
                "type": "INTEGER",
                "description": "Hauteur cible pour le redimensionnement d'image"
            },
            "scale": {
                "type": "NUMBER",
                "description": "Facteur d'échelle pour le redimensionnement d'image (ex. 0.5)"
            },
            "quality": {
                "type": "INTEGER",
                "description": "Qualité 1-100 pour la compression image/vidéo"
            },
            "start": {
                "type": "STRING",
                "description": "Heure de début pour trim : secondes ou HH:MM:SS"
            },
            "end": {
                "type": "STRING",
                "description": "Heure de fin pour trim : secondes ou HH:MM:SS"
            },
            "timestamp": {
                "type": "STRING",
                "description": "Horodatage pour l'extraction d'image vidéo HH:MM:SS"
            },
            "column": {
                "type": "STRING",
                "description": "Nom de colonne pour le filtre/tri CSV"
            },
            "value": {
                "type": "STRING",
                "description": "Valeur de filtre pour le filtre CSV"
            },
            "condition": {
                "type": "STRING",
                "description": "Condition de filtre : equals|contains|gt|lt"
            },
            "ascending": {
                "type": "BOOLEAN",
                "description": "Ordre de tri pour le tri CSV (défaut : true)"
            },
            "save": {
                "type": "BOOLEAN",
                "description": "Enregistrer le résultat dans un fichier (défaut : true)"
            },
            "destination": {
                "type": "STRING",
                "description": "Dossier de sortie pour l'extraction d'archive"
            }
        },
        "required": []
    },
    "handler": file_processor,
}
