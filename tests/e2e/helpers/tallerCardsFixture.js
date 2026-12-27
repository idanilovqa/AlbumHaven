// Cards taller than the gallery estimates, among the rows a deep gallery has not drawn yet, seeded into the run's own
// isolated database: every title of the synthetic large library fits one line. Every sixth album of the given artists
// is shown with a corrected title of more than two lines and a corrected edition, which then takes a third line. Two
// lines are not enough on a phone, whose estimate leaves room for them. The rows are three cards wide, so tall and
// one-line rows alternate. Only albums without corrected values are used, each is known by the fixture's edition, and
// all of them are put back afterwards, even on failure.
import { executeFixtureSql, FIXTURE_LIBRARY_SQL } from './seriesTreeFixture.js';

const TALLER_CARD_EDITION = 'Taller Cards Fixture';
const LONG_ENDING = ' and the Complete Recordings of the Winter Sessions at the Old Harbour Hall with Every Alternate Take';
const sql = (value) => `'${String(value).replaceAll("'", "''")}'`;

export async function removeTallerCards() {
  await executeFixtureSql(`
    update library.local_albums
    set corrected_title = null, corrected_edition = null, other_local_edition = false
    where library_id = (${FIXTURE_LIBRARY_SQL}) and corrected_edition = ${sql(TALLER_CARD_EDITION)}`);
}

export async function seedTallerCards(artists) {
  await removeTallerCards();
  const seeded = Number(await executeFixtureSql(`
    with listed as (
      select albums.id, row_number() over (
        partition by albums.artist_id order by albums.release_year nulls last, albums.title, albums.album_key) as n
      from library.local_albums albums
      join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = (${FIXTURE_LIBRARY_SQL})
        and artists.name in (${artists.map(sql).join(', ')})
    ), taller as (
      update library.local_albums albums
      set corrected_title = albums.title || ${sql(LONG_ENDING)}, corrected_edition = ${sql(TALLER_CARD_EDITION)},
          other_local_edition = true
      from listed
      where listed.id = albums.id and listed.n % 6 = 1 and albums.corrected_title is null
        and albums.corrected_edition is null and not albums.other_local_edition
      returning albums.artist_id
    )
    select count(distinct artist_id) from taller`));
  if (!seeded) throw new Error('No album of the given artists could be given a taller card.');
}
