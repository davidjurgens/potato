/**
 * cursor_reveal: the text moves without a window scroll or resize.
 *
 * Word rects are viewport coordinates, measured on the first mousemove and
 * cached. Only window resize and scroll cleared them. Content above the text
 * changing height (an image loading, a display_logic section opening), or a
 * scrolling panel around the text, moves every word without either event, so
 * the pointer was matched to the wrong word and that index was saved in the
 * samples.
 *
 * jsdom has no layout: each word is laid out on one line, 100 px per word,
 * starting at the box's top-left, and the test moves the box.
 */

const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '../../potato/static/cursor-reveal.js'), 'utf8');

const WORD = 100;
const LINE = 20;
let boxTop = 100;

function page() {
  document.body.innerHTML = `
    <form class="annotation-form cursor-reveal" data-schema-name="read"
          data-reveal-text="alpha beta gamma" data-reveal-settings='{"sample_ms": 20}'>
      <div class="cursor-reveal-text"></div>
      <p class="cursor-reveal-status"></p>
      <input type="hidden" class="cursor-reveal-input" value="">
    </form>`;
  const box = document.querySelector('.cursor-reveal-text');
  box.getBoundingClientRect = () => ({left: 0, top: boxTop, width: 3 * WORD, height: LINE,
                                      right: 3 * WORD, bottom: boxTop + LINE});
  // eslint-disable-next-line no-eval
  (0, eval)(SRC);
  window.CursorReveal.restore();
  box.querySelectorAll('.cursor-reveal-word').forEach((span) => {
    const i = Number(span.dataset.index);
    span.getBoundingClientRect = () => ({left: i * WORD, right: (i + 1) * WORD - 10,
                                         top: boxTop, bottom: boxTop + LINE});
  });
  return box;
}

// Samples are kept at most every sample_ms, so each move is 100 ms after the last.
let clock = 0;
jest.spyOn(performance, 'now').mockImplementation(() => clock);

function moveTo(box, x, y) {
  clock += 100;
  box.dispatchEvent(new MouseEvent('mousemove', {clientX: x, clientY: y, bubbles: true}));
}

function lastWordRecorded(box) {
  box.dispatchEvent(new MouseEvent('mouseleave'));
  const samples = JSON.parse(document.querySelector('.cursor-reveal-input').value).samples;
  return samples[samples.length - 1][3];
}

beforeEach(() => { boxTop = 100; });

test('a word is found where it is after the text moved without a scroll or resize', () => {
  const box = page();
  moveTo(box, 150, 110);                 // on "beta"
  expect(lastWordRecorded(box)).toBe(1);

  boxTop = 400;                          // a section above opened: the text is 300 px lower
  moveTo(box, 250, 410);                 // on "gamma", where it is now
  expect(lastWordRecorded(box)).toBe(2);
});

test('the word under the pointer is still found when nothing moved', () => {
  const box = page();
  moveTo(box, 50, 110);
  moveTo(box, 250, 110);
  expect(lastWordRecorded(box)).toBe(2);
});
