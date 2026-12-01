/**
 * Focus survives a redraw when a person's id ends in a backslash.
 *
 * render() put back focus by building `[data-fk="..."]` from the focused
 * control's key, which holds the person's id. Only `"` was escaped, so an id
 * ending in `\` escaped the closing quote and the selector threw after the
 * network had been drawn (CodeQL #472).
 */

const { loadStatic, bootCollab, applyTeam } = require('./misc-collab-harness');

const CONFIG = JSON.stringify({
    schema: 'net', layout: 'stacked',
    stages: [{ type: 'name_generator', id: 'mentioned', title: 'People', prompt: 'Add', min_alters: 0 }],
}).replace(/"/g, '&quot;');

const answer = (people) => JSON.stringify({
    alters: people.map(([id, name]) => ({ id, name, named_in: ['mentioned'] })),
    attributes: {}, ties: [], positions: {}, census: {}, tie_attributes: {},
});

function boot(stored) {
    document.body.innerHTML = `<input type="hidden" id="instance_id" value="item-1">
    <form id="net" class="annotation-form ego-network" action="javascript:void(0)"
          data-annotation-type="ego_network" data-schema-name="net"
          data-ego-config="${CONFIG}" data-grid-columns="1">
        <fieldset schema="net"><div class="en-root"></div>
            <input type="hidden" class="annotation-input ego-network-input"
                   id="net_net_hidden" name="net:::net" schema="net" label_name="net"
                   validation="" value="" data-server-set="true">
        </fieldset>
    </form>`;
    document.getElementById('net_net_hidden').value = stored;
    delete window.PotatoEgoNetwork;
    delete window.potatoCollabWidgets;
    loadStatic('ego-network.js');
    return bootCollab();
}

test('a redraw puts focus back on a control keyed by an id ending in a backslash', () => {
    const odd = 'a1\\';
    const { client } = boot(answer([[odd, 'Ann'], ['a2', 'Bob']]));
    const remove = Array.from(document.querySelectorAll('[data-fk]'))
        .find((n) => n.getAttribute('data-fk') === 'rm-mentioned-' + odd);
    expect(remove).toBeTruthy();
    remove.focus();

    expect(() => applyTeam(client, 'net', { net: answer([[odd, 'Ann'], ['a3', 'Cara']]) }))
        .not.toThrow();
    expect(document.activeElement.getAttribute('data-fk')).toBe('rm-mentioned-' + odd);
});
