export default {
  id: "tape",
  async setup(ctx) {
    await ctx.session.hook("context", ({ messages }) =>
      augment(ctx.location.directory, messages, "content"))
  }
}
