import logging
import os
from pathlib import Path
from typing import List, Optional, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from src.params import Params

def expected_plot_files(drone_count: int) -> int:
    """One view per aircraft and one combined view, each in light and dark."""
    return 2 * (drone_count + 1)


def save_plot_variants(figure, filename: str, dpi: int, **save_options) -> None:
    """Render the same figure in light/dark palettes without changing path colors.

    The unsuffixed file remains the light/print-compatible public filename.
    Styling is figure-local; another Matplotlib job cannot inherit dark rcParams.
    """
    from matplotlib.text import Text

    suffix = Path(filename).suffix.lower()
    if suffix not in {'.jpg', '.jpeg', '.png'}:
        raise ValueError('Plot variants support JPEG or PNG output')
    image_format = 'png' if suffix == '.png' else 'jpg'
    figure.savefig(filename, dpi=dpi, format=image_format, **save_options)
    background, foreground, grid = '#111d2b', '#e3ebf3', '#415268'
    figure.set_facecolor(background)
    for axis in figure.axes:
        axis.set_facecolor(background)
        axis.tick_params(colors=foreground)
        for dimension in (axis.xaxis, axis.yaxis, getattr(axis, 'zaxis', None)):
            if dimension is None:
                continue
            dimension.label.set_color(foreground)
            if hasattr(dimension, 'set_pane_color'):
                dimension.set_pane_color((0.067, 0.114, 0.169, 1))
            if hasattr(dimension, '_axinfo'):
                dimension._axinfo['grid']['color'] = grid
            if hasattr(dimension, 'line'):
                dimension.line.set_color(grid)
        legend = axis.get_legend()
        if legend is not None:
            legend.get_frame().set_facecolor(background)
            legend.get_frame().set_edgecolor(grid)
    for text in figure.findobj(Text):
        text.set_color(foreground)
    dark_path = str(Path(filename).with_name(Path(filename).stem + '_dark' + suffix))
    figure.savefig(dark_path, dpi=dpi, format=image_format, facecolor=background, **save_options)

def setup_matplotlib_style():
    """
    Configure global Matplotlib styling for professional visualizations.
    """
    plt.rcParams['font.family'] = 'sans-serif'
    plt.rcParams['font.sans-serif'] = ['DejaVu Sans', 'Liberation Sans']
    plt.rcParams.update({
        'axes.facecolor': 'white',
        'figure.facecolor': 'white',
        'font.size': 12,
        'axes.titlesize': 14,
        'axes.labelsize': 12,
        'legend.fontsize': 10,
        'figure.dpi': 150  # Set default figure DPI to 150 for smaller size
    })

def extract_drone_id(filename: str) -> str:
    """
    Extract numerical drone ID from filenames like 'Drone1.csv' -> '1'.
    """
    return ''.join(filter(str.isdigit, filename))

def compute_plot_limits(data_list: List[pd.DataFrame]) -> Tuple[float, float, float, float, float, float]:
    """
    Determine consistent 3D plot bounds in an N–E–Up coordinate system
    for multiple drones.
    
    We have columns in NED:
       px = north, py = east, pz = down
    So we plot up = -pz for the Z-axis.

    Returns: (n_min, n_max, e_min, e_max, u_min, u_max)
    for consistent bounding across all drones.
    """
    all_n, all_e, all_up = [], [], []
    for df in data_list:
        n  = df['px']      # N
        e  = df['py']      # E
        up = -df['pz']     # Up = - Down
        all_n.append(n)
        all_e.append(e)
        all_up.append(up)

    # Concatenate all values to find global min/max
    all_n  = pd.concat(all_n)
    all_e  = pd.concat(all_e)
    all_up = pd.concat(all_up)

    # We center the bounding box around midpoints
    max_range = np.array([
        all_n.max() - all_n.min(),
        all_e.max() - all_e.min(),
        all_up.max() - all_up.min()
    ]).max() / 2.0

    mid_n  = (all_n.max()  + all_n.min())  * 0.5
    mid_e  = (all_e.max()  + all_e.min())  * 0.5
    mid_up = (all_up.max() + all_up.min()) * 0.5

    return (
        mid_n - max_range,  mid_n + max_range,
        mid_e - max_range,  mid_e + max_range,
        mid_up - max_range, mid_up + max_range
    )

def plot_drone_paths(
    base_dir: str,
    show_plots: bool = False,
    high_quality: bool = True,
    processed_dir: Optional[str] = None,
    plots_dir: Optional[str] = None,
):
    """
    3D path visualization in a North–East–Up frame.

    We read from the 'processed' folder, which now stores NED columns:
      px = north, py = east, pz = down

    For plotting, we do:
      north = px
      east  = py
      up    = -pz

    Steps:
      1) For each drone, create a single 3D plot with axes labeled N–E–Up.
      2) Create a combined 3D plot overlaying all drone paths.
      3) Axes are labeled as (North (m), East (m), Up (m)) with indicative arrows.
    """
    logging.info("[plot_drone_paths] ============================================")
    logging.info("[plot_drone_paths] Starting 3D visualization generation...")
    logging.info("[plot_drone_paths] ============================================")

    if high_quality:
        setup_matplotlib_style()

    # Determine folder based on simulation mode
    if processed_dir is None or plots_dir is None:
        base_folder = 'shapes_sitl' if Params.sim_mode else 'shapes'
        processed_dir = processed_dir or os.path.join(base_dir, base_folder, 'swarm', 'processed')
        plots_dir = plots_dir or os.path.join(base_dir, base_folder, 'swarm', 'plots')
    os.makedirs(plots_dir, exist_ok=True)

    processed_files = sorted(f.name for f in Path(processed_dir).glob('*.csv'))
    if not processed_files:
        logging.error("[plot_drone_paths] ❌ ERROR: No processed CSV files found.")
        raise RuntimeError("Cannot generate plots: No processed CSV files found")

    logging.info(f"[plot_drone_paths] ✅ Found {len(processed_files)} processed file(s).")
    logging.info(f"[plot_drone_paths] Input files: {sorted(processed_files)}")

    # Color mapping
    num_drones    = len(processed_files)
    # Keep aircraft colors identical across themes, with no near-black paths.
    colormap      = plt.colormaps['tab10']

    # For combined plot bounding
    drone_data = []
    color_dict = {file: colormap(i % 10) for i, file in enumerate(processed_files)}

    ###################################################
    # Single-Drone Plots
    ###################################################
    for file in processed_files:
        df_path = os.path.join(processed_dir, file)
        df = pd.read_csv(df_path)
        drone_data.append(df)

        # Convert pz=down -> up = -pz
        north = df['px']  # N
        east  = df['py']  # E
        up    = -df['pz'] # Up

        fig = plt.figure(figsize=(14, 10))
        ax  = fig.add_subplot(111, projection='3d')

        drone_id = extract_drone_id(file)
        color    = color_dict[file]

        # Plot path
        ax.plot(north, east, up, color=color, linewidth=2, alpha=0.85)
        # Mark the starting point
        ax.scatter(north.iloc[0], east.iloc[0], up.iloc[0],
                   color=color, s=80, edgecolor='black')

        # Axes labels (N, E, Up)
        ax.set_xlabel('← South | North → (m)', fontweight='bold')
        ax.set_ylabel('← West | East → (m)',   fontweight='bold')
        ax.set_zlabel('← Down | Up → (m)',     fontweight='bold')

        # Title referencing the drone
        ax.set_title(f"Drone {drone_id} Path (N–E–Up)", fontweight='bold')

        # Set a vantage angle
        ax.view_init(elev=30, azim=-60)

        plt.tight_layout()
        single_out = os.path.join(plots_dir, f'drone_{drone_id}_path.jpg')
        # Save as jpg with a lower DPI to optimize file size; note that 'quality' is not supported here.
        save_plot_variants(fig, single_out, dpi=60)

        if show_plots:
            plt.show()
        plt.close(fig)

    ###################################################
    # Combined Plot
    ###################################################
    fig_c = plt.figure(figsize=(16, 12))
    ax_c  = fig_c.add_subplot(111, projection='3d')

    # Uniform bounding
    n_min, n_max, e_min, e_max, u_min, u_max = compute_plot_limits(drone_data)
    ax_c.set_xlim(n_min, n_max)
    ax_c.set_ylim(e_min, e_max)
    ax_c.set_zlim(u_min, u_max)

    # We'll use some fraction of the bounding box for an offset
    offset_n = 0.02 * (n_max - n_min)  # 2% of the n-range
    offset_e = 0.02 * (e_max - e_min)  # 2% of the e-range

    for file in processed_files:
        df      = pd.read_csv(os.path.join(processed_dir, file))
        color   = color_dict[file]
        drone_id= extract_drone_id(file)

        north = df['px']
        east  = df['py']
        up    = -df['pz']

        # Plot the path
        ax_c.plot(north, east, up, color=color, linewidth=2, label=f"Drone {drone_id}")
        # Mark & label launch with "(drone_id)"
        ln, le, lu = north.iloc[0], east.iloc[0], up.iloc[0]
        ax_c.scatter(ln, le, lu, color=color, s=50)

        # Position the text with slight offset so it doesn't collide
        if num_drones <= 12:
            ax_c.text(ln + offset_n, le + offset_e, lu,
                      f"({drone_id})", color=color, fontsize=10)

    # Axis labels
    ax_c.set_xlabel('← South | North → (m)', fontweight='bold')
    ax_c.set_ylabel('← West | East → (m)',   fontweight='bold')
    ax_c.set_zlabel('← Down | Up → (m)',     fontweight='bold')

    ax_c.set_title('Combined Drone Paths (N–E–Up)', fontweight='bold')
    if num_drones <= 12:
        ax_c.legend(loc='best', title='Drone IDs')
    else:
        ax_c.set_title(f'Combined Drone Paths · {num_drones} aircraft (N–E–Up)', fontweight='bold')

    # Similar vantage angle
    ax_c.view_init(elev=30, azim=-60)

    plt.tight_layout()
    combined_out = os.path.join(plots_dir, 'combined_drone_paths.jpg')
    # Save as jpg with a lower DPI to optimize file size; no 'quality' parameter here.
    save_plot_variants(fig_c, combined_out, dpi=100)

    if show_plots:
        plt.show()
    plt.close(fig_c)

    # ====================================================================
    # CRITICAL VALIDATION: Verify all plots were generated
    # ====================================================================
    expected_plot_count = expected_plot_files(len(processed_files))
    actual_plots = [f for f in os.listdir(plots_dir) if f.endswith('.jpg')]
    actual_plot_count = len(actual_plots)

    logging.info("[plot_drone_paths] ============================================")
    logging.info("[plot_drone_paths] Plot Generation Summary:")
    logging.info(f"[plot_drone_paths]   Processed files:  {len(processed_files)}")
    logging.info(f"[plot_drone_paths]   Expected plots:   {expected_plot_count} ({len(processed_files)} individual + 1 combined)")
    logging.info(f"[plot_drone_paths]   Generated plots:  {actual_plot_count}")

    if actual_plot_count == expected_plot_count:
        logging.info(f"[plot_drone_paths] ✅ SUCCESS: All {expected_plot_count} plots generated correctly!")
        logging.info(f"[plot_drone_paths] Generated files: {sorted(actual_plots)}")
    else:
        missing_count = expected_plot_count - actual_plot_count
        logging.error(f"[plot_drone_paths] ⚠️ WARNING: {missing_count} plot(s) missing!")
        logging.error(f"[plot_drone_paths] Expected {expected_plot_count} but found {actual_plot_count}")

        # Raise warning but don't fail the entire process
        logging.warning("[plot_drone_paths] Plot generation incomplete - some visualizations may be missing")

    logging.info("[plot_drone_paths] ============================================")

    logging.info("[plot_drone_paths] All plots generated (N–E–Up).")
