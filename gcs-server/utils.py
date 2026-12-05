# gcs-server/utils.py
import os
import shutil

from mds_logging import get_logger

logger = get_logger("utils")

from params import Params

ALLOWED_EXTENSIONS = {'zip'}

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))

def allowed_file(filename):
    """
    Check if the file has an allowed extension.
    """
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def clear_show_directories(base_dir):
    """
    Clear the swarm subdirectories (skybrush, processed, plots)
    for the current mode (SITL or real).
    
    If Params.sim_mode=True => shapes_sitl/swarm/*
    Else => shapes/swarm/*
    """
    if Params.sim_mode:
        shape_folder = 'shapes_sitl'
    else:
        shape_folder = 'shapes'

    swarm_dir = os.path.join(base_dir, shape_folder, 'swarm')
    directories = [
        os.path.join(swarm_dir, 'skybrush'),
        os.path.join(swarm_dir, 'processed'),
        os.path.join(swarm_dir, 'plots')
    ]
    for directory in directories:
        if not os.path.exists(directory):
            os.makedirs(directory)  # Create if doesn't exist
        for filename in os.listdir(directory):
            file_path = os.path.join(directory, filename)
            try:
                if os.path.isfile(file_path) or os.path.islink(file_path):
                    os.unlink(file_path)
                elif os.path.isdir(file_path):
                    shutil.rmtree(file_path)
                logger.info(f"Deleted {file_path}")
            except Exception as e:
                logger.error(f"Failed to delete {file_path}. Reason: {e}")

    metrics_file = os.path.join(swarm_dir, 'comprehensive_metrics.json')
    if os.path.exists(metrics_file):
        try:
            os.unlink(metrics_file)
            logger.info(f"Deleted {metrics_file}")
        except Exception as e:
            logger.error(f"Failed to delete {metrics_file}. Reason: {e}")


def zip_directory(folder_path, zip_path):
    """Zip the contents of the specified folder."""
    shutil.make_archive(zip_path, 'zip', folder_path)
    return zip_path + '.zip'


def ensure_directory(directory):
    if not os.path.exists(directory):
        os.makedirs(directory)
