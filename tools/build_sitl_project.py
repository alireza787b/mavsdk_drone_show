#!/usr/bin/env python3
"""Build the portable simulation starter from the shipped public fleet and stock shows."""
from argparse import ArgumentParser
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'gcs-server'))

from show_management import generate_custom_show_preview
from src.project_data.custom_show_resources import inspect_custom_show_path, save_custom_show
from src.project_data.assets import AssetStore
from src.project_data.bundles import export_project, import_project, verify_project_bundle
from src.project_data.catalog import ProjectCatalog
from src.project_data.service import ProjectService
from src.project_data.show_resources import save_show_package
from src.project_data.workspace import choose_workspace, read_workspace


def copy_entry(archive, filename, stream):
    # Fixed entry dates make the checked-in distribution reproducible.
    header = ZipInfo(filename)
    header.compress_type = ZIP_DEFLATED
    with archive.open(header, 'w') as target:
        shutil.copyfileobj(stream, target)


def build(output):
    stock = ROOT / 'shapes_sitl/swarm'
    fleet = ROOT / 'app/dashboard/drone-dashboard/public/project-sample.zip'
    with TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        source = work / 'Stock Skybrush demo.zip'
        with ZipFile(source, 'x') as archive:
            for path in sorted((stock / 'skybrush').glob('Drone *.csv')):
                with path.open('rb') as stream:
                    copy_entry(archive, path.name, stream)
        with ZipFile(fleet) as archive:
            project_id = json.loads(archive.read('manifest.json'))['project']['project_id']
        with closing(ProjectCatalog(work / 'catalog.sqlite3')) as catalog:
            service = ProjectService(catalog, AssetStore(work / 'assets'))
            import_project(service, fleet, new_project_id=project_id, actor='packaging')
            reviewed = verify_project_bundle(fleet, workspace_preview=True)
            choose_workspace(service, project_id, expected_tag=read_workspace(catalog)['etag'],
                             candidate_etag=reviewed['candidate_etag'], actor='packaging')
            save_show_package(service, project_id, filename=source.name, archive_path=source,
                              raw_dir=stock / 'skybrush', processed_dir=stock / 'processed',
                              plots_dir=stock / 'plots', metrics_path=stock / 'comprehensive_metrics.json',
                              expected_revision=None, expected_workspace_generation=read_workspace(catalog)['generation'],
                              actor='packaging')
            custom_csv = ROOT / 'shapes_sitl/active.csv'
            previews = {theme: work / filename for theme, filename in (
                ('light', 'trajectory_plot.png'), ('dark', 'trajectory_plot_dark.png'))}
            generate_custom_show_preview(inspect_custom_show_path(custom_csv)['points'], str(previews['light']))
            save_custom_show(service, project_id, filename='Stock custom path.csv', csv_path=custom_csv,
                             previews=previews, expected_revision=None,
                             expected_workspace_generation=read_workspace(catalog)['generation'], actor='packaging')
            export_project(service, project_id, work / 'project.zip')
        packed = work / 'starter.zip'
        with ZipFile(work / 'project.zip') as archive, ZipFile(packed, 'x') as compressed:
            for name in sorted(archive.namelist()):
                with archive.open(name) as stream:
                    copy_entry(compressed, name, stream)
        verify_project_bundle(packed, workspace_preview=True)
        os.link(packed, output)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new output ZIP path')
    build(parser.parse_args().output)
