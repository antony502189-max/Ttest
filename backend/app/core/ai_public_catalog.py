"""Identity and source freshness policy for the isolated guest catalogue."""

from uuid import UUID

PUBLIC_CATALOG_OWNER_ID = UUID("b5653426-de5d-4281-8428-62cfb0f4dc2e")
PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS = 86_400
PUBLIC_CATALOG_SNAPSHOT_MAX_AGE_SECONDS = 4_500
