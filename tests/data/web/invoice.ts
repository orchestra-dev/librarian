import { sum } from "./math";

export const add = (a: number): number => {
  return a + 1;
};

export function total(items: Item[]): number {
  return sum(items.map((i) => i.price));
}

@Component({ selector: "invoice" })
export class Invoice extends Base {
  currency = "SEK";

  @memo
  amount(): number {
    return total(this.items);
  }

  onClick = (e: Event) => {
    this.save();
  };

  static of(items: Item[]): Invoice {
    return new Invoice(items);
  }
}

export interface Item {
  price: number;
}

export type Id = string;
