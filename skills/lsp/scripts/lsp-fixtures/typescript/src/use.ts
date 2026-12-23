import { Greeter, newGreeter } from "./greet.js";

export function use(): string {
  const g: Greeter = newGreeter("a");
  return g.greet();
}
