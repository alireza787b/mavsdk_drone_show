"""Advanced station Hover review/import/rollback through the existing catalog owner."""
from contextlib import closing
from pathlib import Path

from src.project_data.active_station import decode_json
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import MAX_PAYLOAD_BYTES
from src.project_data.service import ProjectService
from src.project_data import hover_installation as hover


def add_hover_command(commands):
    parser = commands.add_parser('hover', help='review, import or restore the installed Hover CSV')
    parser.add_argument('--mode', choices=('real', 'sitl'), required=True)
    parser.add_argument('--data-root', type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--source', type=Path, help='review an absolute legacy CSV path without installing it')
    actions.add_argument('--apply-review', type=Path, help='install the exact source recorded in a saved JSON review')
    actions.add_argument('--rollback', metavar='STATION_REVISION', help='restore the previous selection from current review')


def _report(service, selected):
    if selected.revision:
        hover.verified_descriptor(service, selected)
    return {'revision': selected.revision, 'station_revision': selected.token(),
            'current': selected.current, 'previous': selected.previous}


def run_hover_command(args, paths):
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        if args.source is not None:
            return hover.review_import(service, args.source)
        if args.apply_review is not None:
            with args.apply_review.open('rb') as stream:
                encoded = stream.read(MAX_PAYLOAD_BYTES + 1)
            if len(encoded) > MAX_PAYLOAD_BYTES:
                raise ValueError('Hover review exceeds its supported size')
            review = decode_json(encoded)
            if not isinstance(review, dict) or not isinstance(review.get('path'), str):
                raise ValueError('Expected a complete saved Hover import review')
            selected = hover.apply_import(service, Path(review['path']), review, actor='station-cli')
        elif args.rollback is not None:
            selected = hover.rollback(service, args.rollback, actor='station-cli')
        else:
            selected = hover.selection(catalog)
        return _report(service, selected)
