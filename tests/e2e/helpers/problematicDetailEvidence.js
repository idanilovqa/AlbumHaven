// Read-only measurements of the Problematic Files detail, compared with their Album Details counterparts.

const ICON_STYLE_PROPERTIES = [
  'width', 'height', 'background-color', 'background-image', 'mask-image', '-webkit-mask-image', 'color',
];
const BUTTON_STYLE_PROPERTIES = ['width', 'height', 'padding-top', 'padding-left', 'border-top-width', 'border-radius'];

// An action button and its icon as drawn: the icon artwork, the icon box and the button box.
export async function readActionButtonPresentation(button, icon) {
  // parity-check: allow-read-only-measurement-evaluate -- read the computed icon and button presentation
  const iconStyle = await icon.evaluate((element, properties) => {
    const style = getComputedStyle(element);
    return Object.fromEntries(properties.map((property) => [property, style.getPropertyValue(property)]));
  }, ICON_STYLE_PROPERTIES);
  // parity-check: allow-read-only-measurement-evaluate -- read the computed icon and button presentation
  const buttonStyle = await button.evaluate((element, properties) => {
    const style = getComputedStyle(element);
    return {
      classes: Array.from(element.classList).filter((name) => /^(action-button|ui-button)/.test(name)).sort(),
      ...Object.fromEntries(properties.map((property) => [property, style.getPropertyValue(property)])),
    };
  }, BUTTON_STYLE_PROPERTIES);
  return { icon: iconStyle, button: buttonStyle };
}

// What the user sees of a control: its text, colour, opacity, pointer and height.
export async function readControlAppearance(control) {
  // parity-check: allow-read-only-measurement-evaluate -- read the computed control appearance
  return control.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      text: String(element.textContent || '').replace(/\s+/g, ' ').trim(),
      pressed: element.getAttribute('aria-pressed'),
      disabled: Boolean(element.disabled),
      color: style.color,
      opacity: style.opacity,
      cursor: style.cursor,
      height: element.getBoundingClientRect().height,
    };
  });
}
