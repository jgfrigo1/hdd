#!/usr/bin/env python3
"""
Enhanced Virtual Hard Drive Manager
Python + PySide6 GUI for managing rclone remotes & mounts on Windows.

Requirements:
    pip install PySide6 psutil

Place rclone portable in ./rclone (rclone.exe). If WinFsp is not installed,
provide the WinFsp installer in ./rclone too (installer name guessed).
"""

import sys
import os
import threading
import subprocess
import time
import re
import configparser
import string
import shutil
import json
import logging
from pathlib import Path
from functools import partial
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
from enum import Enum
from datetime import datetime
import webbrowser

from PySide6 import QtCore, QtWidgets, QtGui
import psutil

# ---------------------------
# Configuration / constants
# ---------------------------

APP_TITLE = "Gestor d'unitats de disc dur virtual"
APP_VERSION = "2.0"
RCLONE_DIR = Path('./rclone').resolve()
RCLONE_EXE = RCLONE_DIR / 'rclone.exe'
RCLONE_CONFIG = RCLONE_DIR / 'rclone.conf'
WINFSP_PATHS = [
    Path("C:/Program Files/WinFsp"),
    Path("C:/Program Files (x86)/WinFsp")
]
WINFSP_INSTALLER_GLOB = "winfsp*"
LOGS_DIR = Path('./rclone_logs').resolve()
LOGS_DIR.mkdir(exist_ok=True)

# Enhanced mount options
MOUNT_OPTIONS_COMMON = [
    "--vfs-cache-mode", "full",
    "--vfs-cache-max-age", "1h",
    "--vfs-read-chunk-size", "128M",
    "--vfs-read-chunk-size-limit", "off",
    "--buffer-size", "16M"
]

LETTERS = list(string.ascii_uppercase)

class ServiceType(Enum):
    GOOGLE_DRIVE = ("drive", "Google Drive")
    MEGA = ("mega", "Mega")
    DROPBOX = ("dropbox", "Dropbox")
    ONEDRIVE = ("onedrive", "OneDrive (Manual Setup)")
    ADVANCED = ("advanced", "Advanced Configuration")

@dataclass
class MountInfo:
    remote: str
    letter: str
    process: 'ManagedProcess'
    logfile: Path
    mount_time: float

# ---------------------------
# Enhanced logging setup
# ---------------------------

def setup_logging():
    """Setup enhanced logging configuration"""
    log_format = '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    logging.basicConfig(
        level=logging.INFO,
        format=log_format,
        handlers=[
            logging.FileHandler(LOGS_DIR / 'app.log', encoding='utf-8'),
            logging.StreamHandler()
        ]
    )
    return logging.getLogger(__name__)

logger = setup_logging()

# ---------------------------
# Utility functions
# ---------------------------

def rclone_cmd(*args, capture_output=False, text=True, stdin=subprocess.PIPE, env=None, timeout=30):
    """Enhanced rclone command execution with timeout and better error handling"""
    cmd = [str(RCLONE_EXE)] + list(args)
    logger.debug(f"Executing: {' '.join(cmd)}")
    
    try:
        if capture_output:
            return subprocess.run(cmd, capture_output=True, text=text, env=env, timeout=timeout)
        else:
            return subprocess.Popen(
                cmd, stdin=stdin, stdout=subprocess.PIPE, 
                stderr=subprocess.STDOUT, text=text, env=env
            )
    except subprocess.TimeoutExpired:
        logger.error(f"Command timed out after {timeout}s: {' '.join(cmd)}")
        raise
    except Exception as e:
        logger.error(f"Failed to start application: {e}")
        QtWidgets.QMessageBox.critical(
            None, "Startup Error",
            f"Failed to start {APP_TITLE}:\n{e}"
        )
        sys.exit(1)


def check_rclone_exists() -> bool:
    """Check if rclone executable exists"""
    exists = RCLONE_EXE.exists()
    logger.info(f"Rclone executable {'found' if exists else 'not found'} at {RCLONE_EXE}")
    return exists

def parse_rclone_config_sections() -> List[str]:
    """Parse rclone config file and return list of remote names"""
    if not RCLONE_CONFIG.exists():
        logger.info("Rclone config file not found")
        return []
    
    try:
        config = configparser.ConfigParser()
        config.read(RCLONE_CONFIG, encoding='utf-8')
        sections = list(config.sections())
        logger.info(f"Found {len(sections)} remotes in config")
        return sections
    except Exception as e:
        logger.error(f"Failed to parse rclone config: {e}")
        return []

def is_drive_letter_in_use(letter: str) -> bool:
    """Check if a drive letter is currently in use"""
    letter = letter.upper()
    if len(letter) != 1 or letter not in LETTERS:
        return True
    
    path = Path(f"{letter}:\\")
    is_used = path.exists()
    logger.debug(f"Drive letter {letter}: {'in use' if is_used else 'available'}")
    return is_used

def available_drive_letters() -> List[str]:
    """Get list of available drive letters"""
    available = [l for l in LETTERS if not is_drive_letter_in_use(l)]
    logger.debug(f"Available drive letters: {available}")
    return available

def find_winfsp_installed() -> bool:
    """Check if WinFsp is installed"""
    for path in WINFSP_PATHS:
        if path.exists():
            logger.info(f"WinFsp found at {path}")
            return True
    logger.warning("WinFsp not found in standard locations")
    return False

def find_winfsp_installer() -> Optional[Path]:
    """Find WinFsp installer in rclone directory"""
    try:
        for file in RCLONE_DIR.iterdir():
            if file.is_file() and file.name.lower().startswith("winfsp"):
                logger.info(f"Found WinFsp installer: {file}")
                return file
    except Exception as e:
        logger.error(f"Error searching for WinFsp installer: {e}")
    return None
    
def install_winfsp(installer_path: Path, parent_widget=None) -> bool:
    """Install WinFsp using the provided installer"""
    msg = (f"WinFsp installer found: {installer_path.name}\n"
           "The application will open the installer. Please run it and complete the installation.")

    QtWidgets.QMessageBox.information(parent_widget, "Install WinFsp", msg)

    try:
        subprocess.Popen([str(installer_path)], shell=False)
        return True
    except Exception as e:
        QtWidgets.QMessageBox.critical(
            parent_widget, "Error", 
            f"Failed to run installer: {e}"
        )
        return False

def safe_open_explorer(letter: str):
    """Safely open Windows Explorer for a drive letter"""
    try:
        path = f"{letter}:\\"
        os.startfile(path)
        logger.info(f"Opened explorer for drive {letter}:")
    except Exception as e:
        logger.error(f"Failed to open explorer for {letter}: {e}")
        raise

# ---------------------------
# Enhanced process manager
# ---------------------------

class ProcessState(Enum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    ERROR = "error"

class ManagedProcess:
    """Enhanced process management with better state tracking and error handling"""
    
    def __init__(self, popen: subprocess.Popen, name: str = ""):
        self.popen = popen
        self.name = name
        self.state = ProcessState.STARTING
        self._stdout_lock = threading.Lock()
        self._lines = []
        self._reading = False
        self._reader_thread = None
        self._callbacks = []
        self.start_time = time.time()
        
    def add_line_callback(self, callback):
        """Add callback function to be called for each output line"""
        self._callbacks.append(callback)
    
    def start_reader(self):
        """Start thread to continuously read stdout lines"""
        if self._reading:
            return
            
        self._reading = True
        self.state = ProcessState.RUNNING
        
        def reader():
            try:
                while True:
                    line = self.popen.stdout.readline()
                    if line == '':
                        break
                    line = line.rstrip('\r\n')
                    
                    with self._stdout_lock:
                        self._lines.append(line)
                    
                    # Call all registered callbacks
                    for callback in self._callbacks:
                        try:
                            callback(line)
                        except Exception as e:
                            logger.error(f"Error in line callback: {e}")
                
                # Read remaining output
                rest = self.popen.stdout.read()
                if rest:
                    for line in rest.splitlines():
                        with self._stdout_lock:
                            self._lines.append(line)
                        for callback in self._callbacks:
                            try:
                                callback(line)
                            except Exception:
                                pass
                                
            except Exception as e:
                logger.error(f"Error reading process output: {e}")
                self.state = ProcessState.ERROR
            finally:
                self._reading = False
                if self.popen.poll() is not None:
                    self.state = ProcessState.STOPPED
                    
        self._reader_thread = threading.Thread(target=reader, daemon=True)
        self._reader_thread.start()
    
    def get_lines(self) -> List[str]:
        """Get all output lines captured so far"""
        with self._stdout_lock:
            return list(self._lines)
    
    def is_running(self) -> bool:
        """Check if process is still running"""
        if self.popen is None:
            return False
        return self.popen.poll() is None
    
    def terminate(self, timeout: float = 5.0):
        """Gracefully terminate the process with timeout"""
        if not self.is_running():
            return
            
        self.state = ProcessState.STOPPING
        logger.info(f"Terminating process {self.name}")
        
        try:
            self.popen.terminate()
            try:
                self.popen.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                logger.warning(f"Process {self.name} didn't terminate gracefully, killing...")
                self.popen.kill()
                self.popen.wait(timeout=2.0)
        except Exception as e:
            logger.error(f"Error terminating process {self.name}: {e}")
        finally:
            self.state = ProcessState.STOPPED

# ---------------------------
# Enhanced GUI Components
# ---------------------------

class StatusWidget(QtWidgets.QWidget):
    """Enhanced status widget with icons and better information display"""
    
    def __init__(self):
        super().__init__()
        self.setup_ui()
        
    def setup_ui(self):
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        
        # Status icon
        self.status_icon = QtWidgets.QLabel()
        self.status_icon.setFixedSize(16, 16)
        layout.addWidget(self.status_icon)
        
        # Status text
        self.status_text = QtWidgets.QLabel("Ready")
        layout.addWidget(self.status_text)
        
        layout.addStretch()
        
        # Mount count
        self.mount_count = QtWidgets.QLabel("0 mounted")
        layout.addWidget(self.mount_count)
        
    def update_status(self, text: str, status_type: str = "info"):
        """Update status with text and icon"""
        self.status_text.setText(text)
        
        # Set appropriate icon based on status type
        if status_type == "success":
            self.status_icon.setText("✅")
        elif status_type == "warning":
            self.status_icon.setText("⚠️")
        elif status_type == "error":
            self.status_icon.setText("❌")
        else:
            self.status_icon.setText("ℹ️")
    
    def update_mount_count(self, count: int):
        """Update mount count display"""
        self.mount_count.setText(f"{count} mounted")

class RemoteListWidget(QtWidgets.QListWidget):
    """Enhanced remote list with context menu and better visualization"""
    
    def __init__(self):
        super().__init__()
        self.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)
        
    def show_context_menu(self, position):
        """Show context menu for remote items"""
        item = self.itemAt(position)
        if not item:
            return
            
        menu = QtWidgets.QMenu(self)
        
        # Add actions
        info_action = menu.addAction("Show Info")
        test_action = menu.addAction("Test Connection")
        
        action = menu.exec(self.mapToGlobal(position))
        
        if action == info_action:
            self.show_remote_info(item.text())
        elif action == test_action:
            self.test_remote_connection(item.text())
    
    def show_remote_info(self, remote_name: str):
        """Show detailed information about a remote"""
        try:
            result = rclone_cmd("config", "show", remote_name, capture_output=True)
            if result.returncode == 0:
                info_dialog = QtWidgets.QDialog(self)
                info_dialog.setWindowTitle(f"Remote Info: {remote_name}")
                info_dialog.resize(400, 300)
                
                layout = QtWidgets.QVBoxLayout(info_dialog)
                text_edit = QtWidgets.QPlainTextEdit()
                text_edit.setReadOnly(True)
                text_edit.setPlainText(result.stdout)
                layout.addWidget(text_edit)
                
                close_btn = QtWidgets.QPushButton("Close")
                close_btn.clicked.connect(info_dialog.accept)
                layout.addWidget(close_btn)
                
                info_dialog.exec()
            else:
                QtWidgets.QMessageBox.warning(
                    self, "Error", 
                    f"Failed to get remote info: {result.stderr}"
                )
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Error", 
                f"Error getting remote info: {e}"
            )

    def test_remote_connection(self, remote_name: str):
        """Test connection to a remote"""
        try:
            # Use rclone lsd to test connection
            result = rclone_cmd("lsd", f"{remote_name}:", "--max-depth", "1", capture_output=True, timeout=10)
            
            if result.returncode == 0:
                QtWidgets.QMessageBox.information(
                    self, "Connection Test", 
                    f"✅ Connection to '{remote_name}' successful!"
                )
            else:
                QtWidgets.QMessageBox.warning(
                    self, "Connection Test", 
                    f"❌ Connection to '{remote_name}' failed:\n{result.stderr}"
                )
        except subprocess.TimeoutExpired:
            QtWidgets.QMessageBox.warning(
                self, "Connection Test", 
                f"⏱️ Connection test to '{remote_name}' timed out"
            )
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Connection Test", 
                f"Error testing connection: {e}"
            )
    def show_remote_info(self, remote_name: str):
        """Show detailed information about a remote"""
        try:
            result = rclone_cmd("config", "show", remote_name, capture_output=True)
            if result.returncode == 0:
                info_dialog = QtWidgets.QDialog(self)
                info_dialog.setWindowTitle(f"Remote Info: {remote_name}")
                info_dialog.resize(400, 300)
                
                layout = QtWidgets.QVBoxLayout(info_dialog)
                text_edit = QtWidgets.QPlainTextEdit()
                text_edit.setReadOnly(True)
                text_edit.setPlainText(result.stdout)
                layout.addWidget(text_edit)
                
                close_btn = QtWidgets.QPushButton("Close")
                close_btn.clicked.connect(info_dialog.accept)
                layout.addWidget(close_btn)
                
                info_dialog.exec()
            else:
                QtWidgets.QMessageBox.warning(
                    self, "Error", 
                    f"Failed to get remote info: {result.stderr}"
                )
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Error", 
                f"Error getting remote info: {e}"
            )

    def test_remote_connection(self, remote_name: str):
        """Test connection to a remote"""
        try:
            # Use rclone lsd to test connection
            result = rclone_cmd("lsd", f"{remote_name}:", "--max-depth", "1", capture_output=True, timeout=10)
            
            if result.returncode == 0:
                QtWidgets.QMessageBox.information(
                    self, "Connection Test", 
                    f"✅ Connection to '{remote_name}' successful!"
                )
            else:
                QtWidgets.QMessageBox.warning(
                    self, "Connection Test", 
                    f"❌ Connection to '{remote_name}' failed:\n{result.stderr}"
                )
        except subprocess.TimeoutExpired:
            QtWidgets.QMessageBox.warning(
                self, "Connection Test", 
                f"⏱️ Connection test to '{remote_name}' timed out"
            )
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Connection Test", 
                f"Error testing connection: {e}"
            )
    
#----------------------------
# Main application window
# ---------------------------

class MainWindow(QtWidgets.QMainWindow):
    """Enhanced main window with better UI organization and error handling"""
    
    # Signals for thread-safe GUI updates
    log_signal = QtCore.Signal(str)
    status_signal = QtCore.Signal(str, str)  # message, type
    refresh_signal = QtCore.Signal()
    
    def __init__(self):
        super().__init__()
        self.mount_map: Dict[str, MountInfo] = {}
        self.config_processes: List[ManagedProcess] = []
        self._closing = False
        
        self.setup_ui()
        self.setup_signals()
        self.check_prerequisites()
        self.refresh_all()
        
        # Auto-refresh timer
        self.refresh_timer = QtCore.QTimer()
        self.refresh_timer.timeout.connect(self.auto_refresh)
        self.refresh_timer.start(30000)  # Refresh every 30 seconds
        
        logger.info("Application started")
    
    def setup_ui(self):
        """Setup the user interface with enhanced layout and controls"""
        self.setWindowTitle(f"{APP_TITLE} v{APP_VERSION}")
        self.setMinimumSize(1000, 700)
        self.resize(1200, 800)
        
        # Set application icon (if available)
        self.setWindowIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ComputerIcon))
        
        # Central widget
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QVBoxLayout(central)
        main_layout.setSpacing(10)
        
        # Create main sections
        self.create_toolbar()
        self.create_control_panels(main_layout)
        self.create_tabs_section(main_layout)
        self.create_status_bar()
        
    def create_menu_bar(self):
        """Create application menu bar"""
        menubar = self.menuBar()
        
        # File menu
        file_menu = menubar.addMenu("&File")
        
        open_config_action = QtGui.QAction("Open Config Folder", self)
        open_config_action.triggered.connect(lambda: os.startfile(str(RCLONE_DIR)))
        file_menu.addAction(open_config_action)
        
        open_logs_action = QtGui.QAction("Open Logs Folder", self)
        open_logs_action.triggered.connect(lambda: os.startfile(str(LOGS_DIR)))
        file_menu.addAction(open_logs_action)
        
        file_menu.addSeparator()
        
        exit_action = QtGui.QAction("E&xit", self)
        exit_action.setShortcut("Ctrl+Q")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)
        
        # Tools menu
        tools_menu = menubar.addMenu("&Tools")
        
        rclone_version_action = QtGui.QAction("Check rclone Version", self)
        rclone_version_action.triggered.connect(self.show_rclone_version)
        tools_menu.addAction(rclone_version_action)
        
        # Help menu
        help_menu = menubar.addMenu("&Help")
        
        help_action = QtGui.QAction("Help", self)
        help_action.triggered.connect(self.show_help)
        help_menu.addAction(help_action)
        
        about_action = QtGui.QAction("&About", self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)
    
    def create_toolbar(self):
        """Create application toolbar"""
        toolbar = self.addToolBar("Main")
        toolbar.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        
        # Refresh action
        refresh_action = QtGui.QAction("Refresh", self)
        refresh_action.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_BrowserReload))
        refresh_action.triggered.connect(self.refresh_all)
        refresh_action.setShortcut("F5")
        toolbar.addAction(refresh_action)
        
        toolbar.addSeparator()
        
        # Settings action
        settings_action = QtGui.QAction("Settings", self)
        settings_action.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ComputerIcon))
        settings_action.triggered.connect(self.show_settings)
        toolbar.addAction(settings_action)
        
        # About action
        about_action = QtGui.QAction("About", self)
        about_action.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_MessageBoxInformation))
        about_action.triggered.connect(self.show_about)
        toolbar.addAction(about_action)
    
    def create_control_panels(self, main_layout):
        """Create the main control panels"""
        # Top panel: Create and delete remotes
        top_panel = QtWidgets.QGroupBox("Remote Management")
        top_layout = QtWidgets.QHBoxLayout(top_panel)
        main_layout.addWidget(top_panel)
        
        # Create remote section
        create_group = self.create_remote_creation_panel()
        top_layout.addWidget(create_group)
        
        # Delete remote section
        delete_group = self.create_remote_deletion_panel()
        top_layout.addWidget(delete_group)
        
        # Middle panel: Remote list and mount controls
        middle_panel = QtWidgets.QGroupBox("Mount Management")
        middle_layout = QtWidgets.QHBoxLayout(middle_panel)
        main_layout.addWidget(middle_panel)
        
        # Remote list
        remote_list_group = self.create_remote_list_panel()
        middle_layout.addWidget(remote_list_group)
        
        # Mount controls
        mount_group = self.create_mount_control_panel()
        middle_layout.addWidget(mount_group)
        
        # Explorer controls
        explorer_group = self.create_explorer_panel()
        middle_layout.addWidget(explorer_group)
    
    def create_remote_creation_panel(self):
        """Create remote creation panel"""
        group = QtWidgets.QGroupBox("Create Remote")
        layout = QtWidgets.QVBoxLayout(group)
        
        # Service selection
        service_layout = QtWidgets.QHBoxLayout()
        service_layout.addWidget(QtWidgets.QLabel("Service:"))
        
        self.service_combo = QtWidgets.QComboBox()
        for service in ServiceType:
            self.service_combo.addItem(service.value[1], service)
        service_layout.addWidget(self.service_combo)
        layout.addLayout(service_layout)
        
        # Remote name input
        name_layout = QtWidgets.QHBoxLayout()
        name_layout.addWidget(QtWidgets.QLabel("Name:"))
        
        self.remote_name_edit = QtWidgets.QLineEdit()
        self.remote_name_edit.setPlaceholderText("e.g., my_drive")
        name_layout.addWidget(self.remote_name_edit)
        layout.addLayout(name_layout)
        
        # Create button
        self.create_btn = QtWidgets.QPushButton("Create Remote")
        self.create_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_FileDialogNewFolder))
        self.create_btn.clicked.connect(self.on_create_remote)
        layout.addWidget(self.create_btn)
        
        return group
    
    def create_remote_deletion_panel(self):
        """Create remote deletion panel"""
        group = QtWidgets.QGroupBox("Delete Remote")
        layout = QtWidgets.QVBoxLayout(group)
        
        # Remote selection
        select_layout = QtWidgets.QHBoxLayout()
        select_layout.addWidget(QtWidgets.QLabel("Remote:"))
        
        self.delete_combo = QtWidgets.QComboBox()
        select_layout.addWidget(self.delete_combo)
        layout.addLayout(select_layout)
        
        # Delete button
        self.delete_btn = QtWidgets.QPushButton("Delete Remote")
        self.delete_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_TrashIcon))
        self.delete_btn.clicked.connect(self.on_delete_remote)
        layout.addWidget(self.delete_btn)
        
        return group
    
    def create_remote_list_panel(self):
        """Create remote list panel"""
        group = QtWidgets.QGroupBox("Available Remotes")
        layout = QtWidgets.QVBoxLayout(group)
        
        self.remotes_list = RemoteListWidget()
        self.remotes_list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        layout.addWidget(self.remotes_list)
        
        return group
    
    def create_mount_control_panel(self):
        """Create mount control panel"""
        group = QtWidgets.QGroupBox("Mount Controls")
        layout = QtWidgets.QVBoxLayout(group)
        
        # Drive letter selection
        letter_layout = QtWidgets.QHBoxLayout()
        letter_layout.addWidget(QtWidgets.QLabel("Drive Letter:"))
        
        self.letter_combo = QtWidgets.QComboBox()
        letter_layout.addWidget(self.letter_combo)
        layout.addLayout(letter_layout)
        
        # Mount button
        self.mount_btn = QtWidgets.QPushButton("Mount Selected Remote")
        self.mount_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ArrowUp))
        self.mount_btn.setToolTip("Mount the selected remote to the selected free drive letter")
        self.mount_btn.clicked.connect(self.on_mount)
        layout.addWidget(self.mount_btn)
        
        # Unmount button
        self.unmount_btn = QtWidgets.QPushButton("Unmount Selected Drive")
        self.unmount_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_ArrowDown))
        self.unmount_btn.setToolTip("Unmount the selected mounted drive letter")
        self.unmount_btn.clicked.connect(self.on_unmount)
        layout.addWidget(self.unmount_btn)
        
        # Unmount all button
        self.unmount_all_btn = QtWidgets.QPushButton("Unmount All")
        self.unmount_all_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DialogDiscardButton))
        self.unmount_all_btn.clicked.connect(self.on_unmount_all)
        layout.addWidget(self.unmount_all_btn)
        
        return group
    
    def create_explorer_panel(self):
        """Create explorer panel"""
        group = QtWidgets.QGroupBox("Explorer")
        layout = QtWidgets.QVBoxLayout(group)
        
        self.open_btn = QtWidgets.QPushButton("Open in Explorer")
        self.open_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DirOpenIcon))
        self.open_btn.clicked.connect(self.on_open_explorer)
        layout.addWidget(self.open_btn)
        
        return group
    
    def create_tabs_section(self, main_layout):
        """Create tabbed section for logs and mounted drives"""
        tabs = QtWidgets.QTabWidget()
        main_layout.addWidget(tabs)
        
        # Log tab
        self.create_log_tab(tabs)
        
        # Mounted drives tab
        self.create_mounted_drives_tab(tabs)
    
    def create_log_tab(self, tabs):
        """Create log display tab"""
        log_widget = QtWidgets.QWidget()
        log_layout = QtWidgets.QVBoxLayout(log_widget)
        
        # Log controls
        log_controls = QtWidgets.QHBoxLayout()
        
        clear_log_btn = QtWidgets.QPushButton("Clear Log")
        clear_log_btn.clicked.connect(self.clear_log)
        log_controls.addWidget(clear_log_btn)
        
        save_log_btn = QtWidgets.QPushButton("Save Log")
        save_log_btn.clicked.connect(self.save_log)
        log_controls.addWidget(save_log_btn)
        
        log_controls.addStretch()
        log_layout.addLayout(log_controls)
        
        # Log text area
        self.log_text = QtWidgets.QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QtGui.QFont("Consolas", 9))
        log_layout.addWidget(self.log_text)
        
        tabs.addTab(log_widget, "Log")
    
    def create_mounted_drives_tab(self, tabs):
        """Create mounted drives information tab"""
        mounted_widget = QtWidgets.QWidget()
        mounted_layout = QtWidgets.QVBoxLayout(mounted_widget)
        
        self.mounted_table = QtWidgets.QTableWidget()
        self.mounted_table.setColumnCount(5)
        self.mounted_table.setHorizontalHeaderLabels([
            "Drive", "Remote", "Status", "Mount Time", "Actions"
        ])
        self.mounted_table.horizontalHeader().setStretchLastSection(True)
        mounted_layout.addWidget(self.mounted_table)
        
        tabs.addTab(mounted_widget, "Mounted Drives")
    
    def create_status_bar(self):
        """Create enhanced status bar"""
        self.status_widget = StatusWidget()
        self.statusBar().addPermanentWidget(self.status_widget)
    
    def setup_signals(self):
        """Setup signal connections for thread-safe GUI updates"""
        self.log_signal.connect(self.append_log_safe)
        self.status_signal.connect(self.update_status_safe)
        self.refresh_signal.connect(self.refresh_all)
    
    # ---------------------------
    # Enhanced event handlers
    # ---------------------------
    
    def on_create_remote(self):
        """Handle remote creation with improved error handling and user feedback"""
        service_type = self.service_combo.currentData()
        name = self.remote_name_edit.text().strip()

        if not name:
            QtWidgets.QMessageBox.warning(
                self, "Invalid Input",
                "Please enter a name for the remote."
            )
            return

        if not re.match(r'^[a-zA-Z0-9_-]+$', name):
            QtWidgets.QMessageBox.warning(
                self, "Invalid Name",
                "Remote name can only contain letters, numbers, hyphens, and underscores."
            )
            return

        if service_type == ServiceType.ADVANCED:
            self._run_rclone_config_interactive()
            return
        
        # Handle OneDrive with manual dialog
        if service_type == ServiceType.ONEDRIVE:
            self._create_onedrive_manual(name)
            return

        # Handle other services automatically
        self.status_signal.emit(f"Creating remote '{name}'...", "info")

        thread = threading.Thread(
            target=self._create_remote_worker,
            args=(name, service_type),
            daemon=True
        )
        thread.start()
        
    def _create_onedrive_manual(self, name: str):
        """Create OneDrive remote with manual configuration dialog"""
        dialog = OneDriveSetupDialog(name, self)
        if dialog.exec() == QtWidgets.QDialog.Accepted:
            self.log_signal.emit(f"OneDrive remote '{name}' configured manually")
            self.status_signal.emit(f"OneDrive remote '{name}' created", "success")
            self.refresh_all()

    def _create_remote_worker(self, name: str, service_type):
        """Simplified remote creation worker for non-OneDrive services"""
        try:
            args = ["config", "create", name, service_type.value[0]]
            
            proc = rclone_cmd(*args, capture_output=False)
            managed_proc = ManagedProcess(proc, name=f"config:{name}")
            self.config_processes.append(managed_proc)

            def on_line(line):
                self.log_signal.emit(f"[config:{name}] {line}")
                # Handle authentication URLs for other services
                self._handle_auth_line(line, name)

            managed_proc.add_line_callback(on_line)
            managed_proc.start_reader()

            proc.wait()
            
            if proc.returncode == 0:
                self.status_signal.emit(f"Remote '{name}' created successfully", "success")
                self.log_signal.emit(f"Remote creation completed successfully: {name}")
            else:
                self.status_signal.emit(f"Failed to create remote '{name}' (exit code: {proc.returncode})", "error")
                self.log_signal.emit(f"Remote creation failed with exit code: {proc.returncode}")

            self.refresh_signal.emit()

        except Exception as e:
            logger.error(f"Error creating remote {name}: {e}")
            self.status_signal.emit(f"Error creating remote: {e}", "error")
        finally:
            QtCore.QTimer.singleShot(0, lambda: self.create_btn.setEnabled(True))
 

 
    def _show_onedrive_error_help(self, remote_name: str):
        """Show help dialog for OneDrive ObjectHandle errors"""
        try:
            help_dialog = QtWidgets.QMessageBox(self)
            help_dialog.setWindowTitle("OneDrive Configuration Issue")
            help_dialog.setIcon(QtWidgets.QMessageBox.Warning)
            help_dialog.setText(f"OneDrive remote '{remote_name}' encountered an authentication error.")
            help_dialog.setInformativeText(
                "The 'ObjectHandle is Invalid' error usually means:\n\n"
                "• The OneDrive account selection was incorrect\n"
                "• The authentication token has expired\n"
                "• The drive ID is no longer valid\n\n"
                "Recommended solutions:"
            )
            help_dialog.setDetailedText(
                "1. Delete the remote and create it again\n"
                "2. When prompted, select 'Personal OneDrive' (usually option 1)\n"
                "3. Complete browser authentication carefully\n"
                "4. If you have multiple OneDrive accounts, make sure to select the correct one\n"
                "5. Try using 'rclone config' directly in a command prompt for more control\n\n"
                "If the problem persists, the OneDrive account may have restrictions or the drive may be inaccessible."
            )
            
            delete_btn = help_dialog.addButton("Delete Remote", QtWidgets.QMessageBox.ActionRole)
            retry_btn = help_dialog.addButton("Try Again", QtWidgets.QMessageBox.ActionRole)
            close_btn = help_dialog.addButton(QtWidgets.QMessageBox.Close)
            
            help_dialog.exec()
            
            clicked_btn = help_dialog.clickedButton()
            if clicked_btn == delete_btn:
                self._delete_problematic_remote(remote_name)
            elif clicked_btn == retry_btn:
                # Clear the remote name field and suggest retry
                self.remote_name_edit.clear()
                self.remote_name_edit.setPlaceholderText(f"Try again - maybe {remote_name}_new")
                
        except Exception as e:
            self.log_signal.emit(f"Error showing OneDrive help dialog: {e}")

   
    
    def _handle_auth_line(self, line: str, remote_name: str):
        """Handle authentication URL detection and user interaction"""
        auth_keywords = ["open the following url", "go to the following link", "authorize", "auth url"]
        
        if any(keyword in line.lower() for keyword in auth_keywords):
            url_pattern = re.compile(r'https?://[^\s]+')
            match = url_pattern.search(line)
            
            if match:
                url = match.group(0)
                # Show authentication dialog in main thread
                QtCore.QTimer.singleShot(0, lambda: self._show_auth_dialog(url, remote_name))
                


    
    def _show_auth_dialog(self, url: str, remote_name: str):
        """Show authentication dialog and handle browser opening"""
        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("Authentication Required")
        msg_box.setText(f"Remote '{remote_name}' requires browser authentication.")
        msg_box.setInformativeText("Would you like to open the authentication URL in your browser?")
        msg_box.setDetailedText(f"URL: {url}")
        msg_box.setStandardButtons(
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        msg_box.setDefaultButton(QtWidgets.QMessageBox.Yes)
        
        if msg_box.exec() == QtWidgets.QMessageBox.Yes:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
    
    def on_delete_remote(self):
        """Handle remote deletion with confirmation"""
        name = self.delete_combo.currentText()
        
        if not name or name == "(none)":
            QtWidgets.QMessageBox.information(
                self, "No Selection", 
                "Please select a remote to delete."
            )
            return
        
        # Check if remote is currently mounted
        for mount_info in self.mount_map.values():
            if mount_info.remote == name:
                QtWidgets.QMessageBox.warning(
                    self, "Cannot Delete", 
                    f"Remote '{name}' is currently mounted. Please unmount it first."
                )
                return
        
        reply = QtWidgets.QMessageBox.question(
            self, "Confirm Deletion",
            f"Are you sure you want to delete remote '{name}'?\n\nThis action cannot be undone.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        
        if reply != QtWidgets.QMessageBox.Yes:
            return
        
        try:
            result = rclone_cmd("config", "delete", name, capture_output=True)
            
            if result.returncode == 0:
                QtWidgets.QMessageBox.information(
                    self, "Success", 
                    f"Remote '{name}' has been deleted successfully."
                )
                self.log_signal.emit(f"Remote '{name}' deleted successfully")
                self.status_signal.emit(f"Remote '{name}' deleted", "success")
                self.refresh_all()
            else:
                error_msg = result.stderr or result.stdout or "Unknown error"
                QtWidgets.QMessageBox.warning(
                    self, "Deletion Failed", 
                    f"Failed to delete remote '{name}':\n{error_msg}"
                )
                self.log_signal.emit(f"Failed to delete remote '{name}': {error_msg}")
                
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Error", 
                f"An error occurred while deleting remote '{name}':\n{e}"
            )
            self.log_signal.emit(f"Exception deleting remote '{name}': {e}")
    
    def on_mount(self):
        """Handle mounting with enhanced error checking and user feedback"""
        selected_item = self.remotes_list.currentItem()
        if not selected_item:
            QtWidgets.QMessageBox.warning(
                self, "No Selection", 
                "Please select a remote to mount."
            )
            return
        
        remote = selected_item.text().strip()
        
        # Get the actual letter value from combo box data
        letter = self.letter_combo.currentData()
        
        if not letter:
            QtWidgets.QMessageBox.warning(
                self, "No Drive Letter", 
                "Please select an available drive letter."
            )
            return
        
        # Only check if it's in our mount_map for mounted drives
        # For free drives, skip the mount_map check
        combo_text = self.letter_combo.currentText()
        if "(mounted)" in combo_text:
            QtWidgets.QMessageBox.warning(
                self, "Drive Already Mounted", 
                f"Drive letter {letter}: is already mounted by this application."
            )
            return
        
        # For free drives, double-check availability
        if "(free)" in combo_text and is_drive_letter_in_use(letter):
            QtWidgets.QMessageBox.warning(
                self, "Drive Unavailable", 
                f"Drive letter {letter}: became unavailable. Refreshing list."
            )
            self.refresh_letters()
            return
        
        self.mount_btn.setEnabled(False)
        self.status_signal.emit(f"Mounting {remote} to {letter}:", "info")
        
        # Start mounting in background thread
        thread = threading.Thread(
            target=self._mount_worker,
            args=(remote, letter),
            daemon=True
        )
        thread.start()
    
    def _mount_worker(self, remote: str, letter: str):
        """Worker method for mounting in background thread"""
        try:
            mount_point = f"{letter}:"
            logfile = LOGS_DIR / f"mount_{remote}_{letter}_{int(time.time())}.log"
            
            args = ["mount", f"{remote}:", mount_point] + MOUNT_OPTIONS_COMMON + [
                "--log-file", str(logfile), 
                "--log-level", "INFO"
            ]
            
            if RCLONE_CONFIG.exists():
                args += ["--config", str(RCLONE_CONFIG)]
            
            self.log_signal.emit(f"Starting mount: {remote} -> {letter}:")
            logger.info(f"Mount command: {' '.join([str(RCLONE_EXE)] + args)}")
            
            proc = rclone_cmd(*args, capture_output=False)
            managed_proc = ManagedProcess(proc, name=f"mount:{remote}@{letter}")
            
            mount_info = MountInfo(
                remote=remote,
                letter=letter,
                process=managed_proc,
                logfile=logfile,
                mount_time=time.time()
            )
            
            self.mount_map[letter] = mount_info
            
            # IMMEDIATELY refresh UI after adding to mount_map
            self.refresh_signal.emit()
            
            # Setup line callback for mount status monitoring
            mount_success = threading.Event()
            
            def on_line(line):
                self.log_signal.emit(f"[mount {letter}:] {line}")
                
                # Check for mount success indicators
                success_indicators = ["mounted", "serve", "ready"]
                if any(indicator in line.lower() for indicator in success_indicators):
                    mount_success.set()
                
                # Check for error indicators
                error_indicators = ["error", "failed", "cannot"]
                if any(indicator in line.lower() for indicator in error_indicators):
                    self.status_signal.emit(f"Mount error for {letter}:", "error")
            
            managed_proc.add_line_callback(on_line)
            managed_proc.start_reader()
            
            # Wait a bit to see if mount succeeds
            if mount_success.wait(timeout=10):
                self.status_signal.emit(f"Successfully mounted {remote} to {letter}:", "success")
                self.log_signal.emit(f"Mount successful: {remote} -> {letter}:")
            else:
                self.status_signal.emit(f"Mount may be in progress: {remote} -> {letter}:", "warning")
            
            # Refresh UI again to update status
            self.refresh_signal.emit()
            
        except Exception as e:
            logger.error(f"Error mounting {remote} to {letter}: {e}")
            self.status_signal.emit(f"Mount failed: {e}", "error")
            
            # Clean up on failure
            if letter in self.mount_map:
                del self.mount_map[letter]
                # Refresh UI after cleanup
                self.refresh_signal.emit()
        finally:
            # Re-enable mount button
            QtCore.QTimer.singleShot(0, lambda: self.mount_btn.setEnabled(True))
        
    def on_unmount(self):
        """Handle unmounting selected drive from combo box"""
        # Get the selected letter from combo box
        letter = self.letter_combo.currentData()
        combo_text = self.letter_combo.currentText()
        
        if not letter:
            QtWidgets.QMessageBox.warning(
                self, "No Selection",
                "Please select a drive letter."
            )
            return
        
        # Only allow unmounting if it's marked as mounted
        if "(mounted)" not in combo_text:
            QtWidgets.QMessageBox.warning(
                self, "Drive Not Mounted",
                f"Drive {letter}: is not currently mounted by this application."
            )
            return
        
        # Confirm unmount
        remote_name = self.mount_map.get(letter, {}).remote if letter in self.mount_map else "unknown"
        reply = QtWidgets.QMessageBox.question(
            self, "Confirm Unmount",
            f"Unmount drive {letter}: ({remote_name})?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        
        if reply == QtWidgets.QMessageBox.Yes:
            self._unmount_drive(letter)

    
    def _unmount_drive(self, letter: str):
        """Unmount a specific drive with comprehensive cleanup"""
        if letter not in self.mount_map:
            # Try to unmount external mounts
            self._force_unmount_external(letter)
            return
        
        mount_info = self.mount_map[letter]
        self.status_signal.emit(f"Unmounting {letter}:", "info")
        self.log_signal.emit(f"Unmounting {mount_info.remote} from {letter}:")
        
        try:
            # Gracefully terminate the mount process
            mount_info.process.terminate()
            
            # Wait a bit for graceful unmount
            time.sleep(2.0)
            
            # Force cleanup if needed
            self._force_cleanup_drive(letter)
            
            # Remove from tracking
            del self.mount_map[letter]
            
            self.status_signal.emit(f"Successfully unmounted {letter}:", "success")
            self.log_signal.emit(f"Unmount completed: {letter}:")
            
        except Exception as e:
            logger.error(f"Error unmounting {letter}: {e}")
            self.status_signal.emit(f"Unmount error: {e}", "error")
        
        self.refresh_all()
    
    def _force_unmount_external(self, letter: str):
        """Force unmount drives not tracked by this application"""
        try:
            # Try rclone rc command first
            result = rclone_cmd("rc", "vfs/forget", f"fs={letter}:", capture_output=True, timeout=5)
            if result.returncode == 0:
                self.log_signal.emit(f"External drive {letter}: unmounted via rclone rc")
            
        except Exception:
            pass
        
        # Kill rclone processes that might be using this drive
        self._kill_rclone_processes_for_drive(letter)
        
        # Final cleanup
        self._force_cleanup_drive(letter)
        
        self.status_signal.emit(f"Attempted to unmount external drive {letter}:", "warning")
    
    def _kill_rclone_processes_for_drive(self, letter: str):
        """Kill rclone processes associated with a specific drive"""
        killed_count = 0
        
        try:
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    if proc.info['name'] and 'rclone' in proc.info['name'].lower():
                        cmdline = ' '.join(proc.info.get('cmdline') or [])
                        if f"{letter}:" in cmdline:
                            proc.kill()
                            killed_count += 1
                            self.log_signal.emit(f"Killed rclone process PID {proc.pid} for drive {letter}:")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception as e:
            logger.error(f"Error killing rclone processes for {letter}: {e}")
        
        if killed_count > 0:
            self.log_signal.emit(f"Killed {killed_count} rclone process(es) for drive {letter}:")
    
    def _force_cleanup_drive(self, letter: str):
        """Force cleanup drive letter using system commands"""
        try:
            # Use mountvol to remove the mount point
            subprocess.run(
                ["mountvol", f"{letter}:", "/D"], 
                shell=True, 
                stdout=subprocess.DEVNULL, 
                stderr=subprocess.DEVNULL,
                timeout=5
            )
            self.log_signal.emit(f"Force cleanup completed for {letter}:")
        except Exception as e:
            logger.warning(f"Force cleanup failed for {letter}: {e}")
    
    def on_unmount_all(self):
        """Unmount all drives managed by the application"""
        if not self.mount_map:
            QtWidgets.QMessageBox.information(
                self, "No Mounts", 
                "There are no mounted drives to unmount."
            )
            return
        
        reply = QtWidgets.QMessageBox.question(
            self, "Confirm Unmount All",
            f"Are you sure you want to unmount all {len(self.mount_map)} mounted drives?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        
        if reply != QtWidgets.QMessageBox.Yes:
            return
        
        self.status_signal.emit("Unmounting all drives...", "info")
        letters = list(self.mount_map.keys())
        
        for letter in letters:
            self._unmount_drive(letter)
        
        self.status_signal.emit("All drives unmounted", "success")
    
    def on_open_explorer(self):
        """Open Windows Explorer for the selected remote"""
        selected_item = self.remotes_list.currentItem()
        if not selected_item:
            QtWidgets.QMessageBox.warning(
                self, "No Selection", 
                "Please select a remote to open in Explorer."
            )
            return
        
        remote = selected_item.text().strip()
        
        # Find the drive letter for this remote
        for letter, mount_info in self.mount_map.items():
            if mount_info.remote == remote:
                try:
                    safe_open_explorer(letter)
                    self.log_signal.emit(f"Opened Explorer for {remote} ({letter}:)")
                    return
                except Exception as e:
                    QtWidgets.QMessageBox.critical(
                        self, "Explorer Error", 
                        f"Failed to open Explorer for drive {letter}:\n{e}"
                    )
                    return
        
        QtWidgets.QMessageBox.information(
            self, "Not Mounted", 
            f"Remote '{remote}' is not currently mounted to any drive letter."
        )
    
    # ---------------------------
    # UI refresh and update methods
    # ---------------------------
    
    def refresh_all(self):
        """Refresh all UI components"""
        self.refresh_remotes()
        self.refresh_letters()
        self.update_mounted_table()
        self.update_status_display()
    
    def refresh_remotes(self):
        """Refresh the list of available remotes"""
        try:
            sections = parse_rclone_config_sections()
            
            # Update delete combo
            self.delete_combo.clear()
            if not sections:
                self.delete_combo.addItem("(none)")
            else:
                for section in sections:
                    self.delete_combo.addItem(section)
            
            # Update remotes list
            self.remotes_list.clear()
            for remote in sections:
                item = QtWidgets.QListWidgetItem(remote)
                
                # Add visual indicator for mounted remotes
                if any(mount_info.remote == remote for mount_info in self.mount_map.values()):
                    item.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DriveHDIcon))
                    item.setBackground(QtGui.QColor(200, 255, 200))  # Light green
                else:
                    item.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DirClosedIcon))
                
                self.remotes_list.addItem(item)
            
            logger.debug(f"Refreshed {len(sections)} remotes")
            
        except Exception as e:
            logger.error(f"Error refreshing remotes: {e}")
            self.status_signal.emit(f"Error refreshing remotes: {e}", "error")
    
    def refresh_letters(self):
        """Refresh drive letters list to include both free and mounted ones"""
        try:
            current_selection = self.letter_combo.currentText()
            self.letter_combo.clear()

            # First: available letters (for mounting)
            available = available_drive_letters()
            for letter in available:
                self.letter_combo.addItem(f"{letter} (free)", letter)

            # Then: mounted letters (for unmounting)
            for letter in self.mount_map.keys():
                self.letter_combo.addItem(f"{letter} (mounted)", letter)

            # Restore selection if still present
            if current_selection:
                # Extract just the letter from the display text
                letter_only = current_selection.split()[0] if current_selection else ""
                for i in range(self.letter_combo.count()):
                    if self.letter_combo.itemData(i) == letter_only:
                        self.letter_combo.setCurrentIndex(i)
                        break

            logger.debug("Refreshed drive letters: available=%s mounted=%s",
                         available, list(self.mount_map.keys()))
        except Exception as e:
            logger.error(f"Error refreshing drive letters: {e}")
    
    def update_mounted_table(self):
        """Update the mounted drives table"""
        try:
            self.mounted_table.setRowCount(len(self.mount_map))
            
            for row, (letter, mount_info) in enumerate(self.mount_map.items()):
                # Drive letter
                self.mounted_table.setItem(row, 0, QtWidgets.QTableWidgetItem(f"{letter}:"))
                
                # Remote name
                self.mounted_table.setItem(row, 1, QtWidgets.QTableWidgetItem(mount_info.remote))
                
                # Status
                status = "Running" if mount_info.process.is_running() else "Stopped"
                status_item = QtWidgets.QTableWidgetItem(status)
                if status == "Running":
                    status_item.setBackground(QtGui.QColor(200, 255, 200))  # Light green
                else:
                    status_item.setBackground(QtGui.QColor(255, 200, 200))  # Light red
                self.mounted_table.setItem(row, 2, status_item)
                
                # Mount time
                mount_time_str = time.strftime("%H:%M:%S", time.localtime(mount_info.mount_time))
                self.mounted_table.setItem(row, 3, QtWidgets.QTableWidgetItem(mount_time_str))
                
                # Actions - only explorer button now
                actions_widget = QtWidgets.QWidget()
                actions_layout = QtWidgets.QHBoxLayout(actions_widget)
                actions_layout.setContentsMargins(2, 2, 2, 2)
                
                explorer_btn = QtWidgets.QPushButton("Explorer")
                explorer_btn.clicked.connect(partial(safe_open_explorer, letter))
                actions_layout.addWidget(explorer_btn)
                
                self.mounted_table.setCellWidget(row, 4, actions_widget)
            
            # Resize columns to content
            self.mounted_table.resizeColumnsToContents()
            
        except Exception as e:
            logger.error(f"Error updating mounted table: {e}")
    
    def update_status_display(self):
        """Update the status bar display"""
        try:
            mount_count = len(self.mount_map)
            self.status_widget.update_mount_count(mount_count)
            
            if mount_count == 0:
                self.status_widget.update_status("Ready - No drives mounted", "info")
            else:
                self.status_widget.update_status(f"Ready - {mount_count} drives active", "success")
                
        except Exception as e:
            logger.error(f"Error updating status display: {e}")
    
    def auto_refresh(self):
        """Periodic auto-refresh of UI components"""
        if not self._closing:
            self.refresh_all()
    
    # ---------------------------
    # Settings and dialogs
    # ---------------------------
    
    def show_settings(self):
        """Show application settings dialog"""
        dialog = SettingsDialog(self)
        dialog.exec()
    
    def show_about(self):
        """Show about dialog"""
        QtWidgets.QMessageBox.about(
            self, "About",
            f"""
            <h2>{APP_TITLE} v{APP_VERSION}</h2>
            <p>Enhanced virtual hard drive manager using rclone.</p>
            <p><b>Features:</b></p>
            <ul>
                <li>Easy remote creation and management</li>
                <li>Visual mount status monitoring</li>
                <li>Enhanced logging and error handling</li>
                <li>Automatic cleanup and process management</li>
            </ul>
            <p><b>Requirements:</b> rclone, WinFsp, PySide6, psutil</p>
            """
        )
    
    def _run_rclone_config_interactive(self):
        """Open interactive rclone config in new console window"""
        try:
            cmd = f'cmd.exe /k "{RCLONE_EXE} config --config "{RCLONE_CONFIG}""'
            subprocess.Popen(cmd, shell=True)
            self.log_signal.emit("Advanced rclone config opened in new console window")
            self.status_signal.emit("Advanced config opened", "info")
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Error", 
                f"Failed to open rclone config:\n{e}"
            )
            self.log_signal.emit(f"Error opening rclone config: {e}")
    
    # ---------------------------
    # Log management
    # ---------------------------
    
    def append_log_safe(self, text: str):
        """Thread-safe log appending"""
        timestamp = time.strftime("%H:%M:%S")
        formatted_text = f"[{timestamp}] {text}"
        
        self.log_text.appendPlainText(formatted_text)
        
        # Auto-scroll to bottom
        scrollbar = self.log_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        
        # Limit log size to prevent memory issues
        if self.log_text.blockCount() > 1000:
            cursor = self.log_text.textCursor()
            cursor.movePosition(QtGui.QTextCursor.Start)
            cursor.movePosition(QtGui.QTextCursor.Down, QtGui.QTextCursor.KeepAnchor, 100)
            cursor.removeSelectedText()
    
    def update_status_safe(self, message: str, status_type: str):
        """Thread-safe status update"""
        self.status_widget.update_status(message, status_type)
    
    def clear_log(self):
        """Clear the log display"""
        self.log_text.clear()
        self.log_signal.emit("Log cleared")
    
    def save_log(self):
        """Save log to file"""
        filename, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Log", 
            f"rclone_log_{time.strftime('%Y%m%d_%H%M%S')}.txt",
            "Text files (*.txt);;All files (*.*)"
        )
        
        if filename:
            try:
                with open(filename, 'w', encoding='utf-8') as f:
                    f.write(self.log_text.toPlainText())
                self.status_signal.emit(f"Log saved to {filename}", "success")
            except Exception as e:
                QtWidgets.QMessageBox.critical(
                    self, "Save Error", 
                    f"Failed to save log:\n{e}"
                )
    
    # ---------------------------
    # Prerequisites check
    # ---------------------------
    
    def check_prerequisites(self):
        """Check and handle application prerequisites"""
        # Check rclone
        if not check_rclone_exists():
            QtWidgets.QMessageBox.critical(
                self, "Missing Dependency", 
                f"rclone.exe not found at {RCLONE_EXE}\n\n"
                f"Please place rclone.exe in {RCLONE_DIR}"
            )
            self.log_signal.emit("ERROR: rclone not found")
            sys.exit(1)
        
        self.log_signal.emit("rclone found successfully")
        
        # Check WinFsp
        if not find_winfsp_installed():
            installer = find_winfsp_installer()
            if installer:
                self._handle_winfsp_installation(installer)
            else:
                QtWidgets.QMessageBox.warning(
                    self, "WinFsp Not Found",
                    "WinFsp is required for mounting drives but is not installed.\n\n"
                    "Please install WinFsp manually or place the installer in the rclone directory."
                )
                self.log_signal.emit("WARNING: WinFsp not found")
        else:
            self.log_signal.emit("WinFsp detected successfully")
    
    def _handle_winfsp_installation(self, installer_path: Path):
        """Handle WinFsp installation process"""
        reply = QtWidgets.QMessageBox.question(
            self, "Install WinFsp",
            f"WinFsp installer found: {installer_path.name}\n\n"
            "WinFsp is required for mounting drives. Would you like to run the installer now?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        
        if reply == QtWidgets.QMessageBox.Yes:
            try:
                subprocess.Popen([str(installer_path)], shell=False)
                
                QtWidgets.QMessageBox.information(
                    self, "Installation Started",
                    "WinFsp installer has been started.\n\n"
                    "Please complete the installation and restart this application."
                )
                
                self.log_signal.emit(f"WinFsp installer launched: {installer_path}")
                
                # Offer to recheck after installation
                self._offer_winfsp_recheck()
                
            except Exception as e:
                QtWidgets.QMessageBox.critical(
                    self, "Installation Error",
                    f"Failed to run WinFsp installer:\n{e}"
                )
                self.log_signal.emit(f"Error launching WinFsp installer: {e}")
    
    def _offer_winfsp_recheck(self):
        """Offer to recheck WinFsp installation"""
        reply = QtWidgets.QMessageBox.question(
            self, "Recheck Installation",
            "Would you like to check if WinFsp is now installed?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        
        if reply == QtWidgets.QMessageBox.Yes:
            if find_winfsp_installed():
                QtWidgets.QMessageBox.information(
                    self, "Success", 
                    "WinFsp installation detected successfully!"
                )
                self.log_signal.emit("WinFsp installation confirmed")
            else:
                QtWidgets.QMessageBox.warning(
                    self, "Not Detected",
                    "WinFsp installation not detected. You may need to restart the application."
                )

def show_rclone_version(self):
    """Show rclone version information"""
    try:
        result = rclone_cmd("version", capture_output=True)
        if result.returncode == 0:
            QtWidgets.QMessageBox.information(
                self, "rclone Version", 
                result.stdout
            )
        else:
            QtWidgets.QMessageBox.warning(
                self, "Error", 
                f"Failed to get rclone version: {result.stderr}"
            )
    except Exception as e:
        QtWidgets.QMessageBox.critical(
            self, "Error", 
            f"Error getting rclone version: {e}"
        )

    def show_help(self):
        """Show help information"""
        help_text = """
        <h3>Virtual Hard Drive Manager Help</h3>
        
        <h4>Getting Started:</h4>
        <ol>
            <li>Create a remote by selecting a service and entering a name</li>
            <li>Follow the authentication process if required</li>
            <li>Select the remote and choose a drive letter</li>
            <li>Click 'Mount' to mount the remote as a drive</li>
            <li>Use 'Open in Explorer' to access your files</li>
        </ol>
        
        <h4>Keyboard Shortcuts:</h4>
        <ul>
            <li>F5 - Refresh</li>
            <li>Ctrl+Q - Exit</li>
        </ul>
        
        <h4>Troubleshooting:</h4>
        <ul>
            <li>Check the Log tab for detailed information</li>
            <li>Ensure WinFsp is installed for mounting</li>
            <li>Use 'Force Unmount' if normal unmount fails</li>
        </ul>
        """
        
        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("Help")
        msg_box.setTextFormat(QtCore.Qt.RichText)
        msg_box.setText(help_text)
        msg_box.exec()

    # ---------------------------
    # Application close handling
    # ---------------------------
    
    def closeEvent(self, event):
        """Handle application close with proper cleanup"""
        if self._closing:
            event.accept()
            return
        
        if self.mount_map:
            reply = QtWidgets.QMessageBox.question(
                self, "Confirm Exit",
                f"There are {len(self.mount_map)} mounted drives.\n\n"
                "Exiting will unmount all drives and stop rclone processes.\n"
                "Do you want to continue?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
            )
            
            if reply != QtWidgets.QMessageBox.Yes:
                event.ignore()
                return
        
        self._closing = True
        self.status_signal.emit("Shutting down application...", "info")
        self.log_signal.emit("Application shutdown initiated")
        
        # Stop auto-refresh timer
        if hasattr(self, 'refresh_timer'):
            self.refresh_timer.stop()
        
        # Cleanup all mounts
        self._cleanup_all_processes()
        
        self.log_signal.emit("Application shutdown complete")
        event.accept()
    
    def _cleanup_all_processes(self):
        """Clean up all managed processes and mounts"""
        try:
            # Terminate all mount processes
            for letter, mount_info in list(self.mount_map.items()):
                try:
                    self.log_signal.emit(f"Terminating mount process for {letter}:")
                    mount_info.process.terminate()
                except Exception as e:
                    logger.error(f"Error terminating mount {letter}: {e}")
            
            # Terminate config processes
            for proc in self.config_processes:
                try:
                    proc.terminate()
                except Exception as e:
                    logger.error(f"Error terminating config process: {e}")
            
            # Wait a bit for graceful termination
            time.sleep(2.0)
            
            # Force cleanup remaining rclone processes
            self._force_cleanup_all_rclone()
            
            # Final drive cleanup
            for letter in list(self.mount_map.keys()):
                self._force_cleanup_drive(letter)
                
        except Exception as e:
            logger.error(f"Error during cleanup: {e}")
    
    def _force_cleanup_all_rclone(self):
        """Force cleanup all rclone processes"""
        try:
            killed_count = 0
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    if proc.info['name'] and 'rclone' in proc.info['name'].lower():
                        proc.kill()
                        killed_count += 1
                        logger.info(f"Killed rclone process PID {proc.pid}")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            
            if killed_count > 0:
                self.log_signal.emit(f"Forcefully terminated {killed_count} rclone processes")
                
        except Exception as e:
            logger.error(f"Error during force cleanup: {e}")


# ---------------------------
# Settings Dialog
# ---------------------------

class SettingsDialog(QtWidgets.QDialog):
    """Settings dialog for application configuration"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setModal(True)
        self.resize(400, 300)
        self.setup_ui()
    
    def setup_ui(self):
        """Setup settings dialog UI"""
        layout = QtWidgets.QVBoxLayout(self)
        
        # Mount options group
        mount_group = QtWidgets.QGroupBox("Mount Options")
        mount_layout = QtWidgets.QFormLayout(mount_group)
        
        self.cache_mode_combo = QtWidgets.QComboBox()
        self.cache_mode_combo.addItems(["off", "minimal", "writes", "full"])
        self.cache_mode_combo.setCurrentText("full")
        mount_layout.addRow("VFS Cache Mode:", self.cache_mode_combo)
        
        self.buffer_size_spin = QtWidgets.QSpinBox()
        self.buffer_size_spin.setRange(1, 512)
        self.buffer_size_spin.setValue(16)
        self.buffer_size_spin.setSuffix(" MB")
        mount_layout.addRow("Buffer Size:", self.buffer_size_spin)
        
        layout.addWidget(mount_group)
        
        # Logging group
        log_group = QtWidgets.QGroupBox("Logging")
        log_layout = QtWidgets.QFormLayout(log_group)
        
        self.log_level_combo = QtWidgets.QComboBox()
        self.log_level_combo.addItems(["ERROR", "WARN", "INFO", "DEBUG"])
        self.log_level_combo.setCurrentText("INFO")
        log_layout.addRow("Log Level:", self.log_level_combo)
        
        self.auto_save_logs = QtWidgets.QCheckBox("Auto-save logs")
        log_layout.addRow(self.auto_save_logs)
        
        layout.addWidget(log_group)
        
        # Buttons
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)


# ---------------------------
# Main application entry point
# ---------------------------

def main():
    """Main application entry point"""
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setApplicationVersion(APP_VERSION)
    
    # Set application style
    app.setStyle('Fusion')
    
    # Create and show main window
    try:
        window = MainWindow()
        window.show()
        
        logger.info(f"Application started successfully - {APP_TITLE} v{APP_VERSION}")
        sys.exit(app.exec())
        
    except Exception as e:
        logger.error(f"Failed to start application: {e}")
        QtWidgets.QMessageBox.critical(
            None, "Startup Error",
            f"Failed to start {APP_TITLE}:\n{e}"
        )
        sys.exit(1)


class OneDriveSetupDialog(QtWidgets.QDialog):
    """Friendly dialog for manual OneDrive setup"""
    
    def __init__(self, remote_name: str, parent=None):
        super().__init__(parent)
        self.remote_name = remote_name
        self.setWindowTitle(f"Setup OneDrive Remote: {remote_name}")
        self.setModal(True)
        self.resize(500, 400)
        self.setup_ui()
    
    def setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        
        # Instructions
        instructions = QtWidgets.QLabel(
            f"<h3>Setting up OneDrive remote '{self.remote_name}'</h3>"
            "<p>OneDrive requires manual configuration due to authentication complexity.</p>"
            "<p>This will open the rclone configuration in a console window where you can:</p>"
            "<ul>"
            "<li>Choose your OneDrive type (Personal vs Business)</li>"
            "<li>Complete browser authentication</li>"
            "<li>Select the correct drive if you have multiple</li>"
            "</ul>"
            "<p><b>Click 'Start Configuration' to begin the setup process.</b></p>"
        )
        instructions.setWordWrap(True)
        instructions.setTextFormat(QtCore.Qt.RichText)
        layout.addWidget(instructions)
        
        # Tips section
        tips = QtWidgets.QGroupBox("Configuration Tips")
        tips_layout = QtWidgets.QVBoxLayout(tips)
        
        tips_text = QtWidgets.QLabel(
            "• Select 'Microsoft OneDrive' when prompted\n"
            "• Choose 'Personal' for personal accounts, 'Business' for work accounts\n"
            "• Complete the browser authentication when prompted\n"
            "• If you have multiple drives, select the one you want to use\n"
            "• The configuration window will close automatically when complete"
        )
        tips_text.setWordWrap(True)
        tips_layout.addWidget(tips_text)
        layout.addWidget(tips)
        
        # Buttons
        button_layout = QtWidgets.QHBoxLayout()
        
        self.start_btn = QtWidgets.QPushButton("Start Configuration")
        self.start_btn.clicked.connect(self.start_configuration)
        button_layout.addWidget(self.start_btn)
        
        button_layout.addStretch()
        
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(cancel_btn)
        
        done_btn = QtWidgets.QPushButton("Done")
        done_btn.clicked.connect(self.accept)
        done_btn.setEnabled(False)
        self.done_btn = done_btn
        button_layout.addWidget(done_btn)
        
        layout.addLayout(button_layout)
    
    def start_configuration(self):
        """Start the manual OneDrive configuration"""
        try:
            cmd = f'cmd.exe /k "{RCLONE_EXE} config create {self.remote_name} onedrive --config "{RCLONE_CONFIG}""'
            subprocess.Popen(cmd, shell=True)
            
            self.start_btn.setEnabled(False)
            self.done_btn.setEnabled(True)
            
            # Update instructions
            self.findChild(QtWidgets.QLabel).setText(
                f"<h3>Configuration Started</h3>"
                f"<p>Please complete the OneDrive setup in the console window that opened.</p>"
                f"<p>When the configuration is complete, click 'Done' to finish.</p>"
            )
            
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "Error", 
                f"Failed to start OneDrive configuration:\n{e}"
            )
            
if __name__ == "__main__":
    main()
