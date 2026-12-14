export const Tape = async ({ directory }) => ({
  "experimental.chat.messages.transform": async (_, { messages }) =>
    augment(directory, messages, "parts")
})
