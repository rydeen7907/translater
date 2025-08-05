"""
オンライン・オフライン対応 統合翻訳アプリケーション (リファクタリング版)

テキスト翻訳、音声認識、音声合成、画像・カメラからのOCR翻訳機能を備えた、
オンライン・オフライン両対応の多機能翻訳ツールです。

■ 主な機能
- オンライン翻訳 (Google Translate) / オフライン翻訳 (Argos Translate)
- 翻訳結果の音声読み上げ (オンライン: gTTS / オフライン: pyttsx3)
- マイクからの音声認識によるテキスト入力 (Google Speech Recognition)
- 画像ファイルやカメラ映像からの文字抽出と翻訳 (Tesseract-OCR)

■ 設計
機能ごとにクラスを分割し、保守性と拡張性を向上させています。
- TranslatorApp: GUIの構築と、各サービスへの処理の委譲
- TranslationService: 翻訳処理 (オンライン/オフライン)
- AudioService: 音声再生・保存 (オンライン/オフライン)
- SpeechRecognitionService: 音声認識処理
- OCRService: 画像からのテキスト抽出処理
- OfflineModelManager: オフラインモデルのダウンロードと管理
- DependencyChecker: 依存ライブラリのチェック

■ 非同期処理
- concurrent.futures.ThreadPoolExecutor: 
    ネットワーク通信やファイルI/Oなどの時間のかかる処理をバックグラウンドで実行し、
    GUIの応答性を維持します。
- multiprocessing: 
    安定性に問題のあるpyttsx3を別プロセスで実行し、アプリケーション本体への影響を隔離します。
"""
# --- 依存ライブラリのインポート ---
import warnings # 警告を抑制する
import tkinter as tk # GUI
import threading # マルチスレッド処理
import os # ファイルパス操作
import importlib.util # ライブラリのインポート
import platform # OS情報取得
import asyncio # 非同期処理
import concurrent.futures # 非同期処理
import multiprocessing # マルチプロセス処理
import queue # キュー処理
import sys # システム関連を操作する
import gc # ガーベジコレクション
from tkinter import ttk, messagebox, filedialog # tkinterのウィジェットとダイアログ

# pkg_resourcesの非推奨警告を抑制
warnings.filterwarnings("ignore", message="pkg_resources is deprecated as an API")

# --- 0. オフライン音声用の隔離されたプロセスタスク ---
def _run_pyttsx3_task(task_queue, task_type, text, lang_code, rate_multiplier, filepath=None):
    """
    この関数は、pyttsx3の操作を処理するために別のプロセスで実行され、
    メインアプリケーションのスレッドやGUIからの完全な分離を保証します。
    """
    try:
        # --- 隔離されたプロセスで依存ライブラリをインポート ---
        import platform
        import pyttsx3 

        # --- Windowsでは、新しいプロセスでCOMを初期化する必要があります ---
        is_windows = platform.system() == "Windows"
        if is_windows:
            import pythoncom
            pythoncom.CoInitialize()

        # --- エンジンの初期化 ---
        driver = "sapi5" if is_windows else "nsss" if platform.system() == "Darwin" else None
        engine = pyttsx3.init(driverName=driver)

        # --- エンジンの設定 ---
        search_code = lang_code.lower().split("-")[0]
        # Argos Translateの 'zt' (繁体字) を 'zh' に正規化
        if search_code == "zt":
            search_code = "zh"

        selected_voice_id = None
        voices = engine.getProperty("voices")

        # 繁体字の場合、台湾または香港の音声を優先的に探す (ヒューリスティック)
        if lang_code.lower() in ["zt", "zh-tw", "zh-hant"]:
            for voice in voices:
                if ("taiwan" in voice.name.lower() or
                    "hong kong" in voice.name.lower() or
                    any(l.lower() in ["zh-tw", "zh-hk"] for l in voice.languages)):
                    selected_voice_id = voice.id
                    break

        # 適切な音声が見つからない場合、または他の言語の場合、言語コードで検索
        if not selected_voice_id:
            for voice in voices:
                for lang in voice.languages:
                    lang_main = lang.lower().split("-")[0]
                    if lang_main == search_code:
                        selected_voice_id = voice.id
                        break
                if selected_voice_id:
                    break

        if not selected_voice_id:
            raise ValueError(f"言語 '{lang_code}' に対応する音声がPCにありません。")

        engine.setProperty("voice", selected_voice_id)
        default_rate = engine.getProperty("rate")
        new_rate = int(default_rate * (0.5 + (rate_multiplier * 0.5)))
        engine.setProperty("rate", new_rate)

        # --- 要求されたタスクを実行 ---
        if task_type == "speak":
            engine.say(text)
        elif task_type == "save":
            engine.save_to_file(text, filepath)
        
        engine.runAndWait()
        task_queue.put(None)  # 成功をNoneで通知

    except Exception as e:
        task_queue.put(e)  # 例外を渡して失敗を通知

    finally:
        # Windowsでは、リソースを解放するためにCOMを非初期化します。
        if is_windows:
            # このチェックは、Windows以外ではpythoncomがインポートされない可能性があるため必要です
            if "pythoncom" in locals():
                pythoncom.CoUninitialize()


# --- 1. 依存ライブラリのチェック ---
class DependencyChecker:
    """
    アプリケーションに必要なライブラリの依存関係をチェックするクラス。
    各機能（共通, オンライン, オフライン, 音声認識）ごとに
    ライブラリが利用可能かどうかのフラグを管理する。
    """
    def __init__(self):
        self.COMMON_DEPS_OK = self._check_common_deps()
        self.ONLINE_DEPS_OK = self._check_online_deps()
        self.OFFLINE_DEPS_OK = self._check_offline_deps()
        self.SPEECH_RECOGNITION_OK = self._check_speech_recognition_deps()
        self.OCR_DEPS_OK = self._check_ocr_deps()
        self.CAMERA_DEPS_OK = self._check_camera_deps()

        if not self.COMMON_DEPS_OK:
            messagebox.showerror(
                "共通ライブラリ不足",
                "基本的なライブラリが不足しています。\n"
                "pip install Babel ttkthemes"
            )
            exit()

    def _check_library(self, lib_name):
        """
        指定されたライブラリがインストールされているか確認する。
        """
        return importlib.util.find_spec(lib_name) is not None

    def _check_common_deps(self):
        """
        共通で必要なライブラリを確認する。
        """
        return all(self._check_library(lib) for lib in ["babel", "ttkthemes"])

    def _check_online_deps(self):
        """
        オンラインモードで必要なライブラリを確認する。
        """
        return all(self._check_library(lib) for lib in ["googletrans", "gtts", "playsound"])

    def _check_offline_deps(self):
        """
        オフラインモードで必要なライブラリを確認する。
        """
        if not all(self._check_library(lib) for lib in ["argostranslate", "pyttsx3"]):
            return False
        # pyttsx3はインストールされていても初期化に失敗することがあるため、実行時に追加でチェック
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.say("")
            engine.runAndWait()
            engine.stop()
        except Exception:
            return False
        return True

    def _check_speech_recognition_deps(self):
        """
        音声認識機能で必要なライブラリを確認する。
        """
        return self._check_library("speech_recognition")

    def _check_ocr_deps(self):
        """
        OCR機能で必要なライブラリを確認する。
        """
        return all(self._check_library(lib) for lib in ["PIL", "pytesseract"])

    def _check_camera_deps(self):
        """
        カメラ機能で必要なライブラリを確認する。
        """
        return self._check_library("cv2")


# --- 2. 機能別サービスクラス ---
class TranslationService:
    """
    翻訳機能を提供するサービスクラス。
    """
    
    def translate(self, mode, source_text, from_lang_code, to_lang_code):
        """
        指定されたモード（オンライン/オフライン）でテキストを翻訳する。

        Returns:
            str: 翻訳されたテキスト。
        Raises:
            Exception: 翻訳中にエラーが発生した場合。
        """
        if mode == "online":
            return self._translate_online(source_text, from_lang_code, to_lang_code)
        elif mode == "offline":
            return self._translate_offline(source_text, from_lang_code, to_lang_code)
        else:
            raise ValueError("無効な翻訳モードです。")

    def _translate_online(self, text, src, dest):
        """
        Google Translateを使用してオンラインで翻訳する。
        """
        from googletrans import Translator
        
        # googletransはasyncioに依存しているため、イベントループを管理する
        async def _do_translate():
            translator = Translator()
            result = await translator.translate(text, src=src, dest=dest)
            return result.text
        
        # 新しいイベントループで非同期関数を実行
        return asyncio.run(_do_translate())

    def _translate_offline(self, text, from_code, to_code):
        """
        Argos Translateを使用してオフラインで翻訳する。
        """
        import argostranslate.translate
        return argostranslate.translate.translate(text, from_code, to_code)


class AudioService:
    """
    音声の再生と保存を行うサービスクラス。
    """

    def __init__(self):
        # multiprocessing.Queueはシリアライズできないため、必要に応じて作成します。
        pass

    def speak(self, mode, text, lang_code, rate_multiplier):
        """
        指定されたモードでテキストを音声再生する。
        """
        if mode == "online":
            self._speak_online(text, lang_code, rate_multiplier)
        elif mode == "offline":
            self._speak_offline(text, lang_code, rate_multiplier)

    def save(self, mode, text, lang_code, rate_multiplier, filepath):
        """
        指定されたモードで音声をファイルに保存する。
        """
        if mode == "online":
            self._save_online(text, lang_code, rate_multiplier, filepath)
        elif mode == "offline":
            self._save_offline(text, lang_code, rate_multiplier, filepath)

    def _speak_online(self, text, lang, rate):
        """
        gTTSを使用してオンラインで音声を再生する。
        """
        from gtts import gTTS
        from playsound import playsound
        
        is_slow = rate < 0.9
        tts = gTTS(text=text, lang=lang, slow=is_slow)
        temp_filename = "temp_audio.mp3"
        try:
            tts.save(temp_filename)
            playsound(temp_filename)
        finally:
            if os.path.exists(temp_filename):
                os.remove(temp_filename)

    def _execute_in_process(self, task_type, text, lang_code, rate_multiplier, filepath=None):
        """
        pyttsx3タスクを実行するための新しいプロセスを生成し、分離を保証します。
        """
        # 子プロセスが結果や例外を返すためのキュー。
        task_queue = multiprocessing.Queue()
        
        # プロセスを作成して開始します。
        process = multiprocessing.Process(
            target=_run_pyttsx3_task,
            args=(task_queue, task_type, text, lang_code, rate_multiplier, filepath)
        )
        process.start()
        process.join() # プロセスの完了を待ちます。

        # プロセスからの結果を確認します。
        try:
            result = task_queue.get_nowait()
            if isinstance(result, Exception):
                raise result # メインスレッドで例外を再発生させます。
        except queue.Empty:
            # これは、プロセスがキューに何も入れずにクラッシュした場合に発生する可能性があります。
            raise RuntimeError("オフライン音声処理プロセスが予期せず終了しました。")

    def _speak_offline(self, text, lang_code, rate_multiplier):
        """
        pyttsx3を使用してオフラインで音声を再生する。
        """
        self._execute_in_process("speak", text, lang_code, rate_multiplier)

    def _save_online(self, text, lang, rate, filepath):
        """
        gTTSを使用して音声をファイルに保存する。
        """
        from gtts import gTTS
        is_slow = rate < 0.9
        tts = gTTS(text=text, lang=lang, slow=is_slow)
        tts.save(filepath)

    def _save_offline(self, text, lang_code, rate_multiplier, filepath):
        """
        pyttsx3を使用して音声をファイルに保存する。
        """
        self._execute_in_process("save", text, lang_code, rate_multiplier, filepath)


class SpeechRecognitionService:
    """
    音声認識機能を提供するサービスクラス。
    """

    def __init__(self):
        import speech_recognition as sr
        self.recognizer = sr.Recognizer()
        self.microphone = sr.Microphone()
        self.stop_listening = None

        # マイクのノイズ調整
        try:
            with self.microphone as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=1)
        except Exception as e:
            raise RuntimeError(f"マイクの初期化に失敗: {e}")

    def start_listening(self, lang_code, recognition_callback):
        """
        バックグラウンドで音声認識を開始する。
        """
        import speech_recognition as sr
        
        # 認識処理をコールバックとして定義
        def callback(recognizer, audio):
            try:
                text = recognizer.recognize_google(audio, language=lang_code)
                recognition_callback(text, None)
            except sr.UnknownValueError:
                recognition_callback(None, "音声を認識できませんでした。")
            except sr.RequestError as e:
                recognition_callback(None, f"音声認識サービスに接続できませんでした: {e}")
            except Exception as e:
                recognition_callback(None, f"音声認識中にエラーが発生しました: {e}")
            finally:
                # 1回の認識でリスナーを停止
                if self.stop_listening:
                    self.stop_listening(wait_for_stop=False)
                    self.stop_listening = None

        # バックグラウンドリスナーを開始
        self.stop_listening = self.recognizer.listen_in_background(
            self.microphone, callback, phrase_time_limit=10
        )

    def stop(self):
        """
        音声認識を停止する。
        """
        if self.stop_listening:
            self.stop_listening(wait_for_stop=False)
            self.stop_listening = None


class OCRService:
    """
    画像からテキストを抽出するOCR機能を提供するサービスクラス。
    """

    def __init__(self):
        # WindowsでTesseractをデフォルト以外の場所にインストールした場合、
        # 以下の行のコメントを解除してパスを指定する必要があります。
        # from pytesseract import pytesseract
        # if platform.system() == "Windows":
        #     pytesseract.tesseract_cmd = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
        pass

    def extract_text(self, image_source, lang_code):
        """
        画像ファイルパスまたはPillow Imageオブジェクトからテキストを抽出する。
        """
        from PIL import Image
        import pytesseract

        # googletrans/argosの言語コードをtesseractのコードにマッピング
        tesseract_lang_map = {
            'ja': 'jpn', 'en': 'eng', 'ko': 'kor',
            'zh': 'chi_sim', 'zt': 'chi_tra', # Argos
            'zh-cn': 'chi_sim', 'zh-tw': 'chi_tra' # Google
        }
        # マッピングにない場合は、そのまま渡してみる (例: 'deu' for German)
        tess_lang = tesseract_lang_map.get(lang_code.lower())
        if not tess_lang:
             # 3文字コードでない場合、マッピングがないとエラーになる可能性が高い
             # ここでは単純化のため、見つからない場合は英語をフォールバックとする
             tess_lang = "eng"

        try:
            # image_sourceがパスかオブジェクトかを判定
            if isinstance(image_source, str): # ファイルパスの場合
                image = Image.open(image_source)
            else: # Pillow Imageオブジェクトの場合
                image = image_source
            text = pytesseract.image_to_string(image, lang=tess_lang)
            return text
        except pytesseract.TesseractNotFoundError:
            # Tesseractがインストールされていない、またはPATHが通っていない場合
            raise RuntimeError(
                "Tesseract-OCRが見つかりません。\n\n"
                "お使いのシステムにTesseract-OCRをインストールし、PATHに追加してください。\n"
                "Windowsの場合、インストーラーでPATHへの追加オプションを有効にすることを推奨します。"
            )
        except pytesseract.TesseractError as e:
            # 言語データがない場合のエラーメッセージは "Failed loading language '...'" を含むことが多い
            if "Failed loading language" in str(e) or "Error opening data file" in str(e):
                 raise RuntimeError(
                    f"Tesseract用の言語データ '{tess_lang}' が見つかりません。\n\n"
                    f"Tesseractをインストールする際に、言語 '{lang_code}' ({tess_lang}) の"
                    "言語パックも一緒にインストールしたか確認してください。"
                 )
            else:
                # その他のTesseract関連エラー
                raise RuntimeError(f"OCR処理中にTesseractエラーが発生しました: {e}")
        except Exception as e:
            # その他の予期せぬエラー
            raise RuntimeError(f"OCR処理中に予期せぬエラーが発生しました: {e}")


class OfflineModelManager:
    """
    オフラインモデルのダウンロードと管理を行うクラス。
    """    
    
    def __init__(self, root, on_complete_callback):
        self.root = root
        self.on_complete_callback = on_complete_callback
        self.progress_window = None

    def reset_models(self):
        """
        UIを表示し、全モデルのアンインストールと再ダウンロードを行う。
        """
        response = messagebox.askyesno(
            "モデルのリセット確認",
            "インストール済みのすべてのオフライン言語モデルを削除し、再ダウンロードします。\n"
            "よろしいですか？ (インターネット接続が必要です)"
        )
        if not response:
            return

        self._show_progress_window("モデルをリセットしています...")
        reset_thread = threading.Thread(target=self._reset_and_redownload_thread)
        reset_thread.start()

    def _reset_and_redownload_thread(self):
        """
        アンインストールと再ダウンロードを別スレッドで実行する。
        """
        try:
            self._uninstall_all_models()
            success = self._download_models()
            self.root.after(0, self._download_done, success, None)
        except Exception as e:
            self.root.after(0, self._download_done, False, e)

    def _uninstall_all_models(self):
        """
        インストール済みのすべてのArgos Translateモデルをアンインストールする。
        """
        import argostranslate.package
        installed = argostranslate.package.get_installed_packages()
        if not installed:
            return
        
        for pkg in installed:
            # 失敗しても処理を止めない
            # 正しい関数名 `uninstall` を使用する
            argostranslate.package.uninstall(pkg)

    def download_models_with_ui(self):
        """
        UIを表示し、別スレッドでダウンロード処理を開始する。
        """
        response = messagebox.askyesno(
            "オフラインモデルの準備",
            "オフライン翻訳を利用するには、言語モデルのダウンロードが必要です。\n"
            "インターネットに接続し、ダウンロードを開始しますか？"
        )
        if not response:
            self.on_complete_callback(False)
            return

        self._show_progress_window("言語モデルをダウンロードしています...")
        # UIの応答性を保つために別スレッドでダウンロードを実行
        download_thread = threading.Thread(target=self._download_and_update_ui)
        download_thread.start()

    def _show_progress_window(self, message):
        """
        モーダルなプログレスウィンドウを表示する。
        """
        if self.progress_window and self.progress_window.winfo_exists():
            self.progress_window.destroy()

        self.progress_window = tk.Toplevel(self.root)
        self.progress_window.title("処理中...")
        self.progress_window.geometry("350x100")
        self.progress_window.transient(self.root)
        self.progress_window.grab_set()  # モーダルにする
        
        ttk.Label(self.progress_window, text=message).pack(pady=20)
        progress_bar = ttk.Progressbar(self.progress_window, mode="indeterminate")
        progress_bar.pack(pady=10, padx=20, fill=tk.X)
        progress_bar.start(10)

    def _download_and_update_ui(self):
        """
        ダウンロードを実行し、完了後にメインスレッドでUIを更新する。
        """
        try:
            success = self._download_models()
            # メインスレッドでUI更新をスケジュール
            self.root.after(0, self._download_done, success, None)
        except Exception as e:
            # メインスレッドでエラー処理をスケジュール
            self.root.after(0, self._download_done, False, e)

    def _download_models(self):
        """
        必要な言語モデルをダウンロードする。
        成功した場合は True を、失敗した場合は False を返す。
        """
        import argostranslate.package

        # 1. パッケージインデックスの更新
        try:
            argostranslate.package.update_package_index()
        except Exception as e:
            # インデックスの更新失敗は、ネットワーク接続の問題が原因であることが多い
            raise ConnectionError(f"パッケージリストの取得に失敗しました。\nインターネット接続やファイアウォールの設定を確認してください。\n\n詳細: {e}")

        available = argostranslate.package.get_available_packages()
        installed = argostranslate.package.get_installed_packages()
        required_codes = ["ja", "zh", "zt", "ko"]

        # 2. 個別の言語モデルのインストール
        for code in required_codes:
            # 英語へのモデル
            pkg_to_en = next(filter(lambda p: p.from_code == code and p.to_code == "en", available), None)
            if pkg_to_en and pkg_to_en not in installed:
                try:
                    pkg_to_en.install()
                except Exception as e:
                    raise IOError(f"モデル '{code} -> en' のインストールに失敗しました。\n{e}")
            # 英語からのモデル
            pkg_from_en = next(filter(lambda p: p.from_code == "en" and p.to_code == code, available), None)
            if pkg_from_en and pkg_from_en not in installed:
                try:
                    pkg_from_en.install()
                except Exception as e:
                    raise IOError(f"モデル 'en -> {code}' のインストールに失敗しました。\n{e}")
        return True

    def _download_done(self, success, error=None):
        """
        プログレスウィンドウを閉じ、最終的なコールバックを呼び出す。
        このメソッドはメインのGUIスレッドで実行される。
        """
        if self.progress_window and self.progress_window.winfo_exists():
            self.progress_window.destroy()
            self.progress_window = None
        
        if error:
            messagebox.showerror("ダウンロードエラー", f"言語モデルのダウンロードに失敗しました:\n{error}")
            
        self.on_complete_callback(success)


# --- 3. メインアプリケーションクラス ---
class TranslatorApp:
    """
    翻訳アプリケーションのメインGUIと、各サービスへの処理の委譲を担当するクラス。
    """

    def __init__(self, root, checker):
        self.root = root
        self.checker = checker

        # --- バックグラウンドタスク用のExecutor ---
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=5)

        # --- サービスの初期化 ---
        self.translation_service = TranslationService()
        self.audio_service = AudioService()
        if self.checker.SPEECH_RECOGNITION_OK:
            try:
                self.speech_service = SpeechRecognitionService()
            except RuntimeError as e:
                messagebox.showerror("初期化エラー", str(e))
                self.checker.SPEECH_RECOGNITION_OK = False
        if self.checker.OCR_DEPS_OK:
            self.ocr_service = OCRService()
        if self.checker.CAMERA_DEPS_OK:
            self.camera_capture = None
        if self.checker.OFFLINE_DEPS_OK:
            self.offline_manager = OfflineModelManager(self.root, self._offline_model_done_callback)

        # --- 状態変数 ---
        self.mode = tk.StringVar(value="online" if checker.ONLINE_DEPS_OK else "offline")
        self.speech_rate = tk.DoubleVar(value=1.0)
        self.offline_models_ready = False
        self.display_to_code_map = {}
        from babel import Locale
        self.ja_locale = Locale("ja")
        self.is_closing = False
        self.camera_window = None

        self._setup_ui()
        self._switch_mode()
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def _on_closing(self):
        """
        アプリケーション終了時の処理。
        """
        self.is_closing = True
        if self.checker.SPEECH_RECOGNITION_OK and hasattr(self, 'speech_service'):
            self.speech_service.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        if self.camera_capture:
            self.camera_capture.release()
        self.root.destroy()

    def _setup_ui(self):
        """
        GUIウィジェットの初期化と配置。
        """
        self.root.geometry("700x650")
        self.root.minsize(500, 350)
        main_frame = ttk.Frame(self.root, padding=10)
        main_frame.pack(fill="both", expand=True)

        self._create_mode_frame(main_frame)
        self._create_lang_frame(main_frame)
        self._create_input_frame(main_frame)
        self._create_button_frame(main_frame)
        self._create_audio_settings_frame(main_frame)
        self._create_output_frame(main_frame)

    def _create_mode_frame(self, parent):
        mode_frame = ttk.LabelFrame(parent, text="翻訳モード")
        mode_frame.pack(fill=tk.X, pady=(0, 10))

        rb_frame = ttk.Frame(mode_frame)
        rb_frame.pack(side=tk.LEFT, padx=10, fill=tk.X, expand=True)

        online_rb = ttk.Radiobutton(rb_frame, text="オンライン (Google)", variable=self.mode, value="online", command=self._switch_mode)
        online_rb.pack(side=tk.LEFT)
        if not self.checker.ONLINE_DEPS_OK: online_rb.config(state="disabled")
        
        offline_rb = ttk.Radiobutton(rb_frame, text="オフライン (Argos)", variable=self.mode, value="offline", command=self._switch_mode)
        offline_rb.pack(side=tk.LEFT, padx=(10, 0))
        if not self.checker.OFFLINE_DEPS_OK: offline_rb.config(state="disabled")

        self.reset_button = ttk.Button(mode_frame, text="モデルをリセット(オフラインのみ)", command=self._confirm_reset_offline_models)
        self.reset_button.pack(side=tk.RIGHT, padx=10)
        if not self.checker.OFFLINE_DEPS_OK:
            self.reset_button.config(state="disabled")

    def _confirm_reset_offline_models(self):
        if self.checker.OFFLINE_DEPS_OK:
            self.offline_manager.reset_models()

    def _create_lang_frame(self, parent):
        lang_frame = ttk.LabelFrame(parent, text="言語")
        lang_frame.pack(fill=tk.X, pady=(0, 10))
        lang_frame.columnconfigure((0, 2), weight=1)
        self.from_lang_combo = ttk.Combobox(lang_frame, state="readonly")
        self.from_lang_combo.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        swap_button = ttk.Button(lang_frame, text="⇔", command=self._swap_languages, width=4)
        swap_button.grid(row=0, column=1, padx=5)
        self.to_lang_combo = ttk.Combobox(lang_frame, state="readonly")
        self.to_lang_combo.grid(row=0, column=2, sticky="ew", padx=(5, 0))

    def _create_input_frame(self, parent):
        input_header = ttk.Frame(parent)
        input_header.pack(fill=tk.X, pady=(10, 2))
        ttk.Label(input_header, text="翻訳するテキスト").pack(side=tk.LEFT)
        if self.checker.OCR_DEPS_OK:
            self.image_button = ttk.Button(input_header, text="🖼️ 画像から翻訳", command=self.translate_from_image)
            self.image_button.pack(side=tk.RIGHT, padx=(0, 5))
        if self.checker.CAMERA_DEPS_OK:
            self.camera_button = ttk.Button(input_header, text="📷 カメラから翻訳", command=self.start_camera_translation)
            self.camera_button.pack(side=tk.RIGHT, padx=(0, 5))
        if self.checker.SPEECH_RECOGNITION_OK:
            self.mic_button = ttk.Button(input_header, text="🎤 音声認識(オンラインのみ)", command=self.start_recognition)
            self.mic_button.pack(side=tk.RIGHT)
        self.input_text = tk.Text(parent, height=6, font=("Helvetica", 12), relief=tk.SOLID, borderwidth=1)
        self.input_text.pack(fill=tk.BOTH, expand=True)

    def _create_button_frame(self, parent):
        buttons = ttk.Frame(parent)
        buttons.pack(fill=tk.X, pady=10)
        buttons.columnconfigure((0, 1, 2, 3), weight=1)
        self.translate_button = ttk.Button(buttons, text="翻訳", command=self.translate_text)
        self.translate_button.grid(row=0, column=0, sticky="ew", padx=(0, 2))
        self.save_text_button = ttk.Button(buttons, text="📝 テキスト保存", command=self.save_text, state="disabled")
        self.save_text_button.grid(row=0, column=1, sticky="ew", padx=2)
        self.speak_button = ttk.Button(buttons, text="🔊 再生", command=self.speak_text, state="disabled")
        self.speak_button.grid(row=0, column=2, sticky="ew", padx=2)
        self.save_audio_button = ttk.Button(buttons, text="💾 音声保存", command=self.save_audio, state="disabled")
        self.save_audio_button.grid(row=0, column=3, sticky="ew", padx=(2, 0))

    def _create_audio_settings_frame(self, parent):
        audio_frame = ttk.LabelFrame(parent, text="音声設定")
        audio_frame.pack(fill=tk.X, pady=(5, 10), padx=2)
        audio_frame.columnconfigure(1, weight=1)
        ttk.Label(audio_frame, text="ゆっくり").grid(row=0, column=0, padx=5)
        self.speed_scale = ttk.Scale(audio_frame, from_=0.0, to=1.0, variable=self.speech_rate, orient=tk.HORIZONTAL)
        self.speed_scale.set(1.0)
        self.speed_scale.grid(row=0, column=1, padx=5, sticky="ew")
        ttk.Label(audio_frame, text="標準").grid(row=0, column=2, padx=5)

    def _create_output_frame(self, parent):
        ttk.Label(parent, text="翻訳結果").pack(anchor=tk.W, pady=(10, 2))
        self.output_text = tk.Text(parent, height=6, font=("Helvetica", 12), state="disabled", relief=tk.SOLID, borderwidth=1, background="#f0f0f0")
        self.output_text.pack(fill=tk.BOTH, expand=True)

    def _switch_mode(self):
        """
        翻訳モードを切り替え、UIを更新する。
        """
        mode = self.mode.get()
        self.root.title(f"{mode.capitalize()} 翻訳アプリ")
        self._set_buttons_state("disabled")
        self.translate_button.config(state="normal")
        self._clear_text_areas()

        if self.checker.SPEECH_RECOGNITION_OK:
            self.mic_button.config(state="normal" if mode == "online" else "disabled")

        if self.checker.OCR_DEPS_OK:
            self.image_button.config(state="normal")

        if self.checker.CAMERA_DEPS_OK:
            self.camera_button.config(state="normal")

        if hasattr(self, 'reset_button'):
            self.reset_button.config(state="normal" if mode == "offline" and self.checker.OFFLINE_DEPS_OK else "disabled")

        if mode == "offline":
            self._enable_offline_mode()
        else: # オンラインモード
            self._update_language_list()

    def _enable_offline_mode(self):
        """
        オフラインモードを有効にする。
        モデルが利用可能かを確認し、利用可能であればUIを更新する。
        利用不可の場合はセットアップを開始する。
        """
        try:
            import argostranslate.package
            installed_packages = argostranslate.package.get_installed_packages()
            
            # 必要なモデルがすべて揃っているかチェックする
            if self._are_required_models_installed(installed_packages):
                self.offline_models_ready = True
                self.translate_button.config(state="normal")
                self._update_language_list()
            else:
                # モデルが不足している場合
                self.offline_models_ready = False
                self.translate_button.config(state="disabled")
                # 不足していることを伝え、ダウンロードを促す
                self.offline_manager.download_models_with_ui()
        except Exception:
            # argostranslateのインポート失敗など、より深刻なエラー
            self.offline_models_ready = False
            self.translate_button.config(state="disabled")
            self.offline_manager.download_models_with_ui()

    def _are_required_models_installed(self, installed_packages):
        """
        アプリケーションが必要とするオフラインモデルがすべてインストールされているか確認する。
        """
        required_codes = ["ja", "zh", "zt", "ko"]
        
        # 各言語について、英語との間の双方向モデルが存在するかチェック
        for code in required_codes:
            to_en_exists = any(p.from_code == code and p.to_code == 'en' for p in installed_packages)
            from_en_exists = any(p.from_code == 'en' and p.to_code == code for p in installed_packages)
            if not (to_en_exists and from_en_exists):
                return False # 1つでも不足していればFalse
        
        return True

    def _update_language_list(self):
        """
        現在のモードに応じて言語リストを更新する。
        """
        # モード切替前の選択言語を保持
        prev_from_lang = self.from_lang_combo.get()
        prev_to_lang = self.to_lang_combo.get()

        mode = self.mode.get()
        display_names = []
        self.display_to_code_map = {}

        if mode == "online":
            from googletrans import LANGUAGES
            for code, name in LANGUAGES.items():
                display_name = self.ja_locale.languages.get(code, name.capitalize())
                self.display_to_code_map[display_name] = code
                display_names.append(display_name)
            default_from, default_to = "日本語", "英語"

        elif mode == "offline" and self.offline_models_ready:
            import argostranslate.translate

            installed_languages = argostranslate.translate.get_installed_languages()
            
            for lang in installed_languages:
                # 中国語の簡体字・繁体字を明確に区別する
                if lang.code == 'zh':
                    display_name = "中国語 (簡体字)"
                elif lang.code == 'zt':
                    display_name = "中国語 (繁体字)"
                else:
                    display_name = self.ja_locale.languages.get(lang.code, lang.name)
                
                # 同じ表示名が重複しないようにチェック
                if display_name not in self.display_to_code_map:
                    self.display_to_code_map[display_name] = lang.code
                    display_names.append(display_name)
            default_from, default_to = "日本語", "英語"

        display_names.sort()
        self.from_lang_combo["values"] = self.to_lang_combo["values"] = display_names

        # 以前の選択が新しいリストに存在すればそれを設定、なければデフォルト値を設定
        if prev_from_lang in display_names:
            self.from_lang_combo.set(prev_from_lang)
        elif default_from in display_names:
            self.from_lang_combo.set(default_from)

        if prev_to_lang in display_names:
            self.to_lang_combo.set(prev_to_lang)
        elif default_to in display_names:
            self.to_lang_combo.set(default_to)

    def _swap_languages(self):
        """
        翻訳元と先の言語を入れ替える。
        """
        from_lang = self.from_lang_combo.get()
        to_lang = self.to_lang_combo.get()
        self.from_lang_combo.set(to_lang)
        self.to_lang_combo.set(from_lang)

    def _clear_text_areas(self):
        self.input_text.delete("1.0", tk.END)
        self.output_text.config(state="normal")
        self.output_text.delete("1.0", tk.END)
        self.output_text.config(state="disabled")

    def _set_buttons_state(self, state):
        """
        翻訳結果に依存するボタンの状態を一括で設定する。
        """
        self.speak_button.config(state=state)
        self.save_text_button.config(state=state)
        self.save_audio_button.config(state=state)

    # --- 非同期処理の呼び出し ---
    def translate_text(self):
        """
        入力テキストを翻訳する非同期タスクを開始する。
        """
        source_text = self.input_text.get("1.0", tk.END).strip()
        if not source_text:
            messagebox.showwarning("警告", "翻訳するテキストを入力してください。")
            return

        self.translate_button.config(state="disabled")
        self._set_buttons_state("disabled")

        future = self.executor.submit(
            self.translation_service.translate,
            self.mode.get(),
            source_text,
            self.display_to_code_map[self.from_lang_combo.get()],
            self.display_to_code_map[self.to_lang_combo.get()]
        )
        future.add_done_callback(self._translation_done_callback)

    def speak_text(self):
        """
        翻訳結果を音声再生する非同期タスクを開始する。
        """
        text = self.output_text.get("1.0", tk.END).strip()
        if not text: return
        self.speak_button.config(state="disabled")
        future = self.executor.submit(
            self.audio_service.speak,
            self.mode.get(),
            text,
            self.display_to_code_map[self.to_lang_combo.get()],
            self.speech_rate.get()
        )
        future.add_done_callback(self._speak_done_callback)

    def save_audio(self):
        """
        翻訳結果を音声ファイルとして保存する。
        """
        text = self.output_text.get("1.0", tk.END).strip()
        if not text: return
        
        ext = ".mp3" if self.mode.get() == "online" else ".wav"
        filepath = filedialog.asksaveasfilename(defaultextension=ext, filetypes=[(f"{ext.upper()} files", f"*{ext}")])
        if not filepath: return

        self.save_audio_button.config(state="disabled")
        future = self.executor.submit(
            self.audio_service.save,
            self.mode.get(),
            text,
            self.display_to_code_map[self.to_lang_combo.get()],
            self.speech_rate.get(),
            filepath
        )
        future.add_done_callback(lambda f: self._save_audio_done_callback(f, filepath))

    def start_recognition(self):
        """
        音声認識を開始する。
        """
        self.mic_button.config(state="disabled")
        self.input_text.delete("1.0", tk.END)
        self.input_text.insert("1.0", "認識中... マイクに向かって話してください。")
        self.input_text.config(foreground="gray")
        
        lang_code = self.display_to_code_map.get(self.from_lang_combo.get(), "ja")
        self.speech_service.start_listening(lang_code, self._recognition_done_callback)

    def translate_from_image(self):
        """
        画像を選択し、OCRと翻訳を行うタスクを開始する。
        """
        filepath = filedialog.askopenfilename(
            title="翻訳する画像を選択",
            filetypes=[("Image files", "*.png *.jpg *.jpeg *.bmp *.tiff"), ("All files", "*.*")]
        )
        if not filepath:
            return

        self.translate_button.config(state="disabled")
        self.image_button.config(state="disabled")
        if self.checker.CAMERA_DEPS_OK: self.camera_button.config(state="disabled")
        self._set_buttons_state("disabled")
        self.input_text.delete("1.0", tk.END)
        self.input_text.insert("1.0", "画像からテキストを抽出中...")
        self.input_text.config(foreground="gray")

        # 翻訳元の言語をOCR言語として使用
        from_lang_code = self.display_to_code_map[self.from_lang_combo.get()]

        future = self.executor.submit(self._run_ocr_and_translation, filepath, from_lang_code)
        future.add_done_callback(self._ocr_translation_done_callback)

    def start_camera_translation(self):
        """
        カメラウィンドウを開き、リアルタイム映像の表示を開始する。
        """
        if self.camera_window and self.camera_window.winfo_exists():
            self.camera_window.lift()
            return

        try:
            import cv2
            self.camera_capture = cv2.VideoCapture(0)
            if not self.camera_capture.isOpened():
                messagebox.showerror("カメラエラー", "カメラを開けませんでした。")
                self.camera_capture = None
                return
        except Exception as e:
            messagebox.showerror("カメラエラー", f"カメラの初期化中にエラーが発生しました: {e}")
            return

        self.camera_window = tk.Toplevel(self.root)
        self.camera_window.title("カメラ翻訳")
        self.camera_window.transient(self.root)

        self.camera_label = ttk.Label(self.camera_window)
        self.camera_label.pack(padx=10, pady=10)

        btn_frame = ttk.Frame(self.camera_window)
        btn_frame.pack(pady=10, fill=tk.X, padx=10)
        ttk.Button(btn_frame, text="キャプチャ＆翻訳", command=self._capture_and_translate).pack(expand=True)

        self.camera_window.protocol("WM_DELETE_WINDOW", self._close_camera_window)
        self._update_camera_feed()

    def _update_camera_feed(self):
        """
        カメラからのフレームを読み取り、UIを更新する。
        """
        if not (self.camera_capture and self.camera_window and self.camera_window.winfo_exists()):
            return
        
        from PIL import Image, ImageTk
        import cv2
        ret, frame = self.camera_capture.read()
        if ret:
            cv2image = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(cv2image)
            imgtk = ImageTk.PhotoImage(image=img)
            self.camera_label.imgtk = imgtk
            self.camera_label.configure(image=imgtk)
        
        self.camera_label.after(30, self._update_camera_feed)

    def _close_camera_window(self):
        """
        カメラウィンドウを閉じ、リソースを解放する。
        """
        if self.camera_capture:
            self.camera_capture.release()
            self.camera_capture = None
        if self.camera_window:
            self.camera_window.destroy()
            self.camera_window = None

    def _capture_and_translate(self):
        """
        現在のカメラフレームをキャプチャし、OCRと翻訳を実行する。
        """
        ret, frame = self.camera_capture.read() if self.camera_capture else (False, None)
        self._close_camera_window()
        if not ret: return

        from_lang_code = self.display_to_code_map[self.from_lang_combo.get()]
        future = self.executor.submit(self._run_ocr_and_translation_from_frame, frame, from_lang_code)
        future.add_done_callback(self._ocr_translation_done_callback)

    def _run_ocr_and_translation(self, image_path, ocr_lang_code):
        """
        OCRと翻訳を連続して実行するヘルパー関数。
        """
        # 1. OCRでテキスト抽出
        extracted_text = self.ocr_service.extract_text(image_path, ocr_lang_code)
        if not extracted_text.strip():
            raise ValueError("画像からテキストを検出できませんでした。")

        # 2. 抽出したテキストを翻訳
        to_lang_code = self.display_to_code_map[self.to_lang_combo.get()]
        translated_text = self.translation_service.translate(
            self.mode.get(),
            extracted_text,
            ocr_lang_code,
            to_lang_code
        )
        return extracted_text, translated_text

    def _run_ocr_and_translation_from_frame(self, frame, ocr_lang_code):
        """
        OpenCVのフレームからOCRと翻訳を連続して実行する。
        """
        from PIL import Image
        import cv2

        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))

        # 1. OCRでテキスト抽出 (Pillow Imageオブジェクトを直接渡す)
        extracted_text = self.ocr_service.extract_text(image, ocr_lang_code)
        if not extracted_text.strip():
            raise ValueError("画像からテキストを検出できませんでした。")

        # 2. 抽出したテキストを翻訳
        to_lang_code = self.display_to_code_map[self.to_lang_combo.get()]
        translated_text = self.translation_service.translate(
            self.mode.get(), extracted_text, ocr_lang_code, to_lang_code
        )
        return extracted_text, translated_text

    # --- 非同期処理のコールバック (UI更新) ---
    def _translation_done_callback(self, future):
        """
        翻訳完了後のUI更新。
        """
        if self.is_closing: return
        try:
            translated_text = future.result()
            self.output_text.config(state="normal")
            self.output_text.delete("1.0", tk.END)
            self.output_text.insert(tk.END, translated_text)
            self.output_text.config(state="disabled")
            self._set_buttons_state("normal")
        except Exception as e:
            messagebox.showerror("翻訳エラー", f"翻訳中に失敗しました：\n{e}")
            self._set_buttons_state("disabled")
        finally:
            self.translate_button.config(state="normal")
            gc.collect() # メモリ解放を試みる

    def _speak_done_callback(self, future):
        """
        音声再生完了後のUI更新。
        """
        if self.is_closing: return
        try:
            future.result()  # 例外が発生したかチェック
        except Exception as e:
            messagebox.showerror("音声再生エラー", f"音声再生中にエラーが発生しました：\n{e}")
        finally:
            self.speak_button.config(state="normal")
            gc.collect() # メモリ解放を試みる

    def _save_audio_done_callback(self, future, filepath):
        """
        音声保存完了後のUI更新。
        """
        if self.is_closing: return
        try:
            future.result()
            messagebox.showinfo("保存完了", f"音声を保存しました:\n{filepath}")
        except Exception as e:
            messagebox.showerror("音声保存エラー", f"音声ファイルの保存に失敗しました：\n{e}")
        finally:
            self.save_audio_button.config(state="normal")
            gc.collect() # メモリ解放を試みる

    def _recognition_done_callback(self, text, error):
        """
        音声認識完了後のUI更新。
        """
        if self.is_closing: return
        self.input_text.config(foreground="black")
        self.input_text.delete("1.0", tk.END)
        if error:
            messagebox.showerror("音声認識エラー", error)
        else:
            self.input_text.insert("1.0", text)
            self.translate_text()  # 認識成功後、自動で翻訳
        if self.checker.SPEECH_RECOGNITION_OK:
            self.mic_button.config(state="normal")

    def _ocr_translation_done_callback(self, future):
        """
        OCRと翻訳完了後のUI更新。
        """
        if self.is_closing: return
        self.input_text.config(foreground="black")
        self.input_text.delete("1.0", tk.END)
        try:
            extracted_text, translated_text = future.result()
            self.input_text.insert("1.0", extracted_text)
            self.output_text.config(state="normal")
            self.output_text.delete("1.0", tk.END)
            self.output_text.insert(tk.END, translated_text)
            self.output_text.config(state="disabled")
            self._set_buttons_state("normal")
        except Exception as e:
            messagebox.showerror("画像翻訳エラー", f"処理中にエラーが発生しました：\n{e}")
            self._set_buttons_state("disabled")
        finally:
            self.translate_button.config(state="normal")
            if self.checker.OCR_DEPS_OK:
                self.image_button.config(state="normal")
            if self.checker.CAMERA_DEPS_OK:
                self.camera_button.config(state="normal")
            gc.collect() # メモリ解放を試みる
            
    def _offline_model_done_callback(self, success):
        """
        オフラインモデルの準備完了/失敗後のUI更新。
        """
        if self.is_closing: return
        if success:
            messagebox.showinfo("準備完了", "オフライン翻訳の準備が整いました。")
            self.offline_models_ready = True
            self.translate_button.config(state="normal")
            self._update_language_list()
        else:
            # 失敗した場合、オンラインモードに戻すか、アプリを閉じる
            if self.checker.ONLINE_DEPS_OK:
                self.mode.set("online")
                self._switch_mode()
            else:
                self.root.destroy()

    # --- 同期処理 ---
    def save_text(self):
        """
        翻訳結果をテキストファイルとして保存する。
        """
        text = self.output_text.get("1.0", tk.END).strip()
        if not text: return
        filepath = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text files", "*.txt")])
        if not filepath: return
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(text)
            messagebox.showinfo("保存完了", f"テキストを保存しました:\n{filepath}")
        except Exception as e:
            messagebox.showerror("保存エラー", f"ファイルの保存に失敗しました：\n{e}")

# --- 4. アプリケーションの起動 ---
def main():
    """
    アプリケーションのメインエントリポイント。
    """
    # WindowsやmacOSで（PyInstallerなどで）パッケージ化した場合に、
    # multiprocessingが正しく動作するために必要です。
    multiprocessing.freeze_support()

    checker = DependencyChecker()
    if not checker.ONLINE_DEPS_OK and not checker.OFFLINE_DEPS_OK:
        messagebox.showerror("ライブラリ不足", "翻訳機能に必要なライブラリが見つかりません。")
        return

    # テーマの設定
    os_name = platform.system()
    theme = "arc"
    if os_name == "Windows": theme = "vista" # vista: Windowsのみ適用
    
    from ttkthemes import ThemedTk
    try:
        root = ThemedTk(theme=theme)
    except tk.TclError:
        root = ThemedTk()

    app = TranslatorApp(root, checker)
    
    # アプリケーション終了時の不要なエラー出力を抑制
    def suppress_stderr():
        """
        このプログラムはライブラリなどのvertionの相性によっては、
        動作には影響しないエラーが発生し、ターミナルに表示されることがあります。
        気になって仕方ないのでこのメソッドで強制的に標準エラー出力を抑制しています。
        """
        sys.stderr.close()
        sys.stderr = open(os.devnull, 'w')
    
    root.protocol("WM_DELETE_WINDOW", lambda: (app._on_closing(), suppress_stderr()))
    root.mainloop()

if __name__ == "__main__":
    main()
