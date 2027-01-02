/** The "Choose which rating to keep" question asked when differently rated copies, folders or albums become one,
 * read as drawn. */
export class RatingChoiceDialog {
  constructor(page) {
    this.page = page;
    this.dialog = page.getByRole('dialog', { name: 'Choose which rating to keep', exact: true });
    // The copies' rows; the gallery's own stars carry the same attribute, so the rows are looked up in the dialog.
    this.rows = this.dialog.locator('[data-rating-choice]');
    this.chosenRows = this.dialog.locator('[data-rating-choice][aria-current="true"]');
    this.keep = this.dialog.locator('#app-form-submit');
    this.cancel = this.dialog.locator('#app-form-cancel');
  }

  rowOf(album) {
    const whole = new RegExp(`^\\s*${album.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`);
    return this.rows.filter({ has: this.page.locator('.utility-list-item-title', { hasText: whole }) });
  }

  // The row of the copy rated ``rating`` out of 10: folders of one album share its name.
  rowRated(rating) {
    return this.rows.filter({ has: this.page.locator(`.navigation-tree-rating[aria-label="Rated ${Number(rating)} out of 10"]`) });
  }

  ratingOf(row) {
    return row.locator('.navigation-tree-rating');
  }

  coverOf(row) {
    return row.locator('.navigation-tree-artwork img.utility-detail-cover-image');
  }
}
