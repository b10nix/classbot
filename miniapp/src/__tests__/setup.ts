import '@testing-library/jest-dom';

if (!window.requestAnimationFrame) {
  window.requestAnimationFrame = (cb) => window.setTimeout(() => cb(Date.now()), 0);
}
if (!Element.prototype.scrollTo) {
  Element.prototype.scrollTo = () => {};
}
