// Greeter says hello. The word Greeter in this comment is not code.
export class Greeter {
  constructor(public name: string) {}

  greet(): string {
    return `hello ${this.name} from Greeter`;
  }
}

export function newGreeter(name: string): Greeter {
  return new Greeter(name);
}
