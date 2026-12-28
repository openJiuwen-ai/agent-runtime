// Provider-private notifications share ACP stdout to preserve delivery order.
exports.name = 'multi-harness-live-stream';
exports.apply = function (ctx) {
  ctx.on('agent/assistant-stream', ({ agent, frame }) => {
    const sessionId = agent && agent.session && agent.session.id;
    if (!sessionId) return;
    process.stdout.write(JSON.stringify({
      jsonrpc: '2.0', method: 'multi_harness/assistant_stream',
      params: { sessionId, frame }
    }) + '\n');
  });
};
